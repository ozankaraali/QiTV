import os
import random
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from services.connection_budget import DENIED, ConnectionBudget

app = QApplication.instance() or QApplication([])


class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.b = ConnectionBudget()
        self.got = []
        self.b.granted.connect(self.got.append)

    def pump(self):
        app.processEvents()

    def test_immediate_grant_is_deferred_and_counted(self):
        t = self.b.request("p", 2, purpose="main")
        self.assertEqual(self.b.in_use("p"), 1)
        self.assertEqual(self.got, [])
        self.pump()
        self.assertEqual(self.got, [t])

    def test_queue_at_limit_then_grant_on_release(self):
        a = self.b.request("p", 1, purpose="main")
        self.pump()
        c = self.b.request("p", 1, purpose="pip")
        self.pump()
        self.assertEqual(self.got, [a])
        self.assertEqual(self.b.in_use("p"), 1)
        self.b.release(a)
        self.pump()
        self.assertEqual(self.got, [a, c])
        self.assertEqual(self.b.holders("p"), ["pip"])

    def test_newest_queued_per_purpose_wins(self):
        a = self.b.request("p", 1, purpose="main")
        self.pump()
        z1 = self.b.request("p", 1, purpose="zap")
        z2 = self.b.request("p", 1, purpose="zap")
        z3 = self.b.request("p", 1, purpose="zap")
        self.b.release(a)
        self.pump()
        self.assertEqual(self.got, [a, z3])
        self.assertNotIn(z1, self.got)
        self.assertNotIn(z2, self.got)

    def test_unlimited(self):
        for _ in range(5):
            self.b.request("p", None, purpose="main")
        self.assertEqual(self.b.in_use("p"), 5)

    def test_providers_are_independent(self):
        self.b.request("a", 1, purpose="main")
        self.b.request("b", 1, purpose="main")
        self.assertEqual((self.b.in_use("a"), self.b.in_use("b")), (1, 1))

    def test_queue_false_is_denied_and_not_queued(self):
        a = self.b.request("p", 1, purpose="main")
        self.pump()
        r = self.b.request("p", 1, purpose="pip", queue=False)
        self.assertEqual(r, DENIED)
        self.b.release(a)
        self.pump()
        self.assertEqual(self.got, [a])
        self.assertEqual(self.b.in_use("p"), 0)

    def test_queue_false_granted_when_free(self):
        a = self.b.request("p", 2, purpose="main")
        r = self.b.request("p", 2, purpose="pip", queue=False)
        self.assertNotEqual(r, DENIED)
        self.assertNotEqual(r, a)

    def test_cancel_queued_and_held(self):
        a = self.b.request("p", 1, purpose="main")
        self.pump()
        q = self.b.request("p", 1, purpose="pip")
        self.b.cancel(q)
        self.b.release(a)
        self.pump()
        self.assertEqual(self.got, [a])
        h = self.b.request("p", 1, purpose="main")
        self.b.cancel(h)
        self.assertEqual(self.b.in_use("p"), 0)

    def test_release_before_deferred_emit_never_fires(self):
        t = self.b.request("p", 1, purpose="main")
        self.b.release(t)
        self.pump()
        self.assertEqual(self.got, [])

    def test_unknown_release_and_cancel_are_noops(self):
        self.b.release(999)
        self.b.cancel(999)
        self.assertEqual(self.b.in_use("p"), 0)

    def test_limit_for(self):
        lf = self.b.limit_for
        self.assertEqual(lf({"type": "XTREAM"}, 3), 3)
        self.assertIsNone(lf({"type": "XTREAM"}, None))
        self.assertEqual(lf({"type": "STB"}, None), 1)
        self.assertIsNone(lf({"type": "M3UPLAYLIST"}, None))
        self.assertEqual(lf({"type": "STB", "max_streams": 2}, None), 2)
        self.assertEqual(lf({"type": "XTREAM", "max_streams": 4}, 1), 4)
        self.assertEqual(lf({"type": "M3UPLAYLIST", "max_streams": 2}, None), 2)
        self.assertEqual(lf({"type": "STB", "max_streams": 0}, None), 1)

    def test_release_of_queued_ticket_drops_it(self):
        a = self.b.request("p", 1, purpose="main")
        self.pump()
        q = self.b.request("p", 1, purpose="pip")
        self.b.release(q)
        self.b.release(a)
        self.pump()
        self.assertEqual(self.got, [a])
        self.assertEqual(self.b.in_use("p"), 0)

    def test_double_release_is_noop(self):
        a = self.b.request("p", 1, purpose="main")
        self.pump()
        self.b.release(a)
        self.b.release(a)
        self.assertEqual(self.b.in_use("p"), 0)

    def test_grant_order_is_fifo_by_newest_request(self):
        a = self.b.request("p", 1, purpose="main")
        self.pump()
        x = self.b.request("p", 1, purpose="x")
        y = self.b.request("p", 1, purpose="y")
        x2 = self.b.request("p", 1, purpose="x")  # replaces x, moves behind y
        self.b.release(a)
        self.pump()
        self.assertEqual(self.got, [a, y])
        self.b.release(y)
        self.pump()
        self.assertEqual(self.got, [a, y, x2])
        self.assertNotIn(x, self.got)

    def test_replacement_grant_counts_one(self):
        a = self.b.request("p", 1, purpose="main")
        self.pump()
        self.b.request("p", 1, purpose="zap")
        z = self.b.request("p", 1, purpose="zap")
        self.b.release(a)
        self.pump()
        self.assertEqual(self.got[-1], z)
        self.assertEqual(self.b.in_use("p"), 1)

    def test_other_provider_queue_not_promoted(self):
        a = self.b.request("a", 1, purpose="main")
        b = self.b.request("b", 1, purpose="main")
        self.pump()
        qb = self.b.request("b", 1, purpose="zap")
        self.b.release(a)
        self.pump()
        self.assertNotIn(qb, self.got)
        self.assertEqual(self.b.in_use("b"), 1)
        self.b.release(b)
        self.pump()
        self.assertIn(qb, self.got)

    def test_denied_release_cancel_ignored(self):
        self.b.release(DENIED)
        self.b.cancel(DENIED)
        self.assertEqual(self.b.in_use("p"), 0)

    def test_relabel_changes_a_held_or_queued_tickets_purpose(self):
        # A swap hands the large picture's slot to the tuner and the small one's to the PiP;
        # their tickets take the new roles' purposes, and nothing is counted twice.
        held = self.b.request("p", 1, purpose="pip")
        self.pump()
        queued = self.b.request("p", 1, purpose="main")
        self.b.relabel(held, "main")
        self.b.relabel(queued, "pip")
        self.assertEqual(self.b.holders("p"), ["main"])
        self.assertEqual(self.b.in_use("p"), 1)
        replacing = self.b.request("p", 1, purpose="pip")  # the newest per purpose wins
        self.b.release(held)
        self.pump()
        self.assertEqual(self.got, [held, replacing])
        self.assertEqual(self.b.holders("p"), ["pip"])
        self.b.relabel(queued, "main")  # gone: ignored, like DENIED and unknown tickets
        self.b.relabel(DENIED, "main")
        self.b.relabel(999, "main")
        self.assertEqual(self.b.holders("p"), ["pip"])

    def test_limit_for_edge_cases(self):
        lf = self.b.limit_for
        self.assertIsNone(lf({"type": "XTREAM"}, 0))
        self.assertIsNone(lf({"type": "XTREAM"}, -2))
        self.assertEqual(lf({"type": "STB", "max_streams": "2"}, None), 2)
        self.assertEqual(lf({"type": "STB", "max_streams": "abc"}, None), 1)
        self.assertEqual(lf({"type": "STB", "max_streams": -1}, None), 1)
        self.assertEqual(lf({"type": "STB", "max_streams": None}, None), 1)


if __name__ == "__main__":
    unittest.main()


class LearnedLimitTests(unittest.TestCase):
    """2.6: a limit learned for the run (a provider that keeps only the newest stream while a
    recording holds one), and whether a stream is free for a purpose."""

    def setUp(self):
        self.b = ConnectionBudget()

    def test_a_learned_limit_caps_requests(self):
        self.b.learn("P", 1)
        self.assertNotEqual(self.b.request("P", None, purpose="rec"), DENIED)
        self.assertEqual(self.b.request("P", None, purpose="main", queue=False), DENIED)

    def test_it_caps_every_providers_limit(self):
        self.b.learn("P", 1)
        self.assertEqual(self.b.limit_for({"name": "P", "type": "M3U"}, None), 1)
        self.assertEqual(self.b.limit_for({"name": "P", "type": "XTREAM"}, 3), 1)
        self.assertIsNone(self.b.limit_for({"name": "Q", "type": "M3U"}, None))
        self.assertEqual((self.b.cap("P", 2), self.b.cap("Q", 2)), (1, 2))

    def test_learning_never_raises_a_limit(self):
        self.b.learn("P", 1)
        self.b.learn("P", 3)
        self.assertEqual(self.b.cap("P", None), 1)

    def test_a_hold_is_taken_at_once_over_a_learned_limit(self):
        self.b.learn("P", 1)
        self.b.request("P", None, purpose="rec")
        ticket = self.b.hold("P", purpose="main")
        self.assertEqual(self.b.entry(ticket), ("P", "main"))
        self.assertEqual(self.b.in_use("P"), 2)
        self.assertEqual(self.b._waiting, {})
        queued = self.b.request("P", None, purpose="pip")  # over the limit: it waits
        self.b.release(ticket)
        self.assertIsNone(self.b.entry(queued))  # one still held: the limit is full
        self.assertEqual(self.b.holders("P"), ["rec"])

    def test_a_release_is_told(self):
        released = []
        self.b.released.connect(released.append)
        ticket = self.b.request("P", 2, purpose="rec")
        self.b.cancel(self.b.request("Q", 2, purpose="main"))
        self.b.release(ticket)
        self.b.release(ticket)  # once
        self.assertEqual(released, ["Q", "P"])


class WaitersTurnTests(unittest.TestCase):
    """A waiter that leaves the queue (cancelled, or asked again) gives the head to the next
    one, which takes the slot that is free under its own limit."""

    def setUp(self):
        self.b = ConnectionBudget()
        self.b.request("P", 2, purpose="main")
        self.small = self.b.request("P", 2, purpose="pip")
        self.one = self.b.request("P", 1, purpose="t2")  # asked while P allowed one stream
        self.two = self.b.request("P", 2, purpose="t3")  # behind it
        self.b.release(self.small)  # one stream in use: none for `one`, which is the head
        self.assertEqual(self.b.holders("P"), ["main"])

    def test_cancelling_the_head_waiter_grants_the_next_one_its_free_slot(self):
        self.b.cancel(self.one)
        self.assertEqual(self.b.holders("P"), ["main", "t3"])

    def test_releasing_the_head_waiters_ticket_grants_the_next_one_too(self):
        self.b.release(self.one)  # still queued: dropped, as a cancel
        self.assertEqual(self.b.holders("P"), ["main", "t3"])

    def test_the_head_waiter_asked_again_goes_behind_the_next_one_which_is_granted(self):
        again = self.b.request("P", 1, purpose="t2")
        self.assertEqual(self.b.holders("P"), ["main", "t3"])
        self.assertIsNone(self.b.entry(again))  # it waits on: two streams, its limit is one


class WaitersModelTests(unittest.TestCase):
    """Any sequence of asks, cancels and releases at one provider, with several limits in
    play: the waiter at the head of the queue never waits while a slot is free under its own
    limit (the head decides: those behind it wait their turn), and a waiter is never granted
    a slot over its limit."""

    PURPOSES = ("main", "pip", "t2", "t3")
    LIMITS = (1, 2, 3)

    def run_sequence(self, seed):
        rng = random.Random(seed)
        budget = ConnectionBudget()
        queue = []  # the model: (ticket, purpose, limit) of those that wait, the head first
        tickets = []  # every ticket ever given
        steps = []
        for _ in range(40):
            roll = rng.random()
            if roll < 0.5 or not tickets:
                purpose, limit = rng.choice(self.PURPOSES), rng.choice(self.LIMITS)
                wait = rng.random() < 0.8
                steps.append(f"ask {purpose} limit {limit}{'' if wait else ' unqueued'}")
                ticket = budget.request("P", limit, purpose=purpose, queue=wait)
                if ticket == DENIED:
                    continue
                tickets.append(ticket)
                queue = [w for w in queue if w[1] != purpose]
                if budget.entry(ticket) is None:  # it waits, in place of its purpose's older ask
                    queue.append((ticket, purpose, limit))
            else:
                ticket = rng.choice(tickets)
                if roll < 0.75:
                    steps.append(f"cancel {ticket}")
                    budget.cancel(ticket)
                else:
                    steps.append(f"release {ticket}")
                    budget.release(ticket)
                queue = [w for w in queue if w[0] != ticket]
            said = f"seed {seed}: {steps}"
            held = len(budget.holders("P"))
            granted = [w for w in queue if budget.entry(w[0]) is not None]  # in this step
            self.assertEqual(granted, queue[: len(granted)], said)  # each in its turn
            before = held - len(granted)
            for place, (_ticket, _purpose, limit) in enumerate(granted, 1):
                self.assertLessEqual(before + place, limit, said)
            queue = queue[len(granted) :]
            if queue:
                self.assertGreaterEqual(held, queue[0][2], said)

    def test_the_head_of_the_queue_never_waits_for_a_slot_that_is_free(self):
        for seed in range(300):
            self.run_sequence(seed)

    def test_immediate_grant_supersedes_older_queued_waiter_for_same_purpose(self):
        budget = ConnectionBudget()
        t0 = budget.request("P", 1, purpose="rec")
        t1 = budget.request("P", 1, purpose="main")  # queued behind rec
        self.assertIsNone(budget.entry(t1))
        t2 = budget.request("P", 2, purpose="main")  # granted immediately
        self.assertEqual(budget.entry(t2), ("P", "main"))
        budget.release(t0)
        budget.release(t2)
        self.assertIsNone(budget.entry(t1))  # superseded waiter never becomes a zombie slot
        self.assertEqual(budget.in_use("P"), 0)

    def test_non_positive_limit_does_not_wedge_queue(self):
        budget = ConnectionBudget()
        t = budget.request("P", 0, purpose="main")
        self.assertEqual(budget.entry(t), ("P", "main"))
        budget.release(t)
        self.assertEqual(budget.in_use("P"), 0)

    def test_rename_providers_merge_deduplicates_waiters_per_purpose(self):
        budget = ConnectionBudget()
        a_hold = budget.request("A", 1, purpose="rec")
        b_hold = budget.request("B", 1, purpose="rec")
        w_a = budget.request("A", 1, purpose="main")
        w_b = budget.request("B", 1, purpose="main")

        class _Renames:
            def of(self, name: str) -> str:
                return "M" if name in ("A", "B") else name

        budget.rename_providers(_Renames())
        self.assertEqual(len(budget._waiting["M"]), 1)
        self.assertEqual(budget._waiting["M"][0].ticket, w_b)
        budget.release(a_hold)
        budget.release(b_hold)
        self.assertIsNone(budget.entry(w_a))
        self.assertEqual(budget.entry(w_b), ("M", "main"))

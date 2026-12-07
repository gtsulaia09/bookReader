"""Job queue: persistence, crash recovery, pause/cancel, retries, deferral, resource switching."""
import time

import pytest

from bookreader import jobs as jobs_mod
from bookreader.jobs import Deferred, JobQueue, TransientError


@pytest.fixture
def q(store, monkeypatch):
    monkeypatch.setattr(jobs_mod.time, "sleep", lambda s: None)  # no real back-off waits in tests
    return JobQueue(store)


def status(store, jid):
    return store.q1("SELECT * FROM jobs WHERE id=?", jid)


def test_runs_in_order_and_dedupes(q, store):
    seen = []
    q.register("work", lambda ctx: seen.append(ctx.payload["n"]))
    a = q.enqueue("work", 1, 1, {"n": 1})
    assert q.enqueue("work", 1, 1, {"n": 99}) == a  # same target already queued
    b = q.enqueue("work", 1, 2, {"n": 2})
    q.run_until_idle()
    assert seen == [1, 2]
    assert status(store, a)["status"] == status(store, b)["status"] == "done"


def test_crash_recovery_requeues_running_jobs(store):
    """A job left 'running' by a crashed process is resumed by the next start-up, and resumes its own work."""
    done_units = set()
    store.x("CREATE TABLE IF NOT EXISTS unit_log(n INTEGER PRIMARY KEY)")

    def handler(ctx):  # idempotent per unit, like translation (per paragraph) and narration (per segment)
        for n in range(5):
            if store.q1("SELECT n FROM unit_log WHERE n=?", n):
                continue
            store.x("INSERT INTO unit_log(n) VALUES(?)", n)
            done_units.add(n)

    q1 = JobQueue(store)
    q1.register("work", handler)
    jid = q1.enqueue("work", 1)
    # simulate a crash mid-job: claimed, 2 units finished, process died
    store.x("UPDATE jobs SET status='running', attempts=1 WHERE id=?", jid)
    store.x("INSERT INTO unit_log(n) VALUES(0)")
    store.x("INSERT INTO unit_log(n) VALUES(1)")

    q2 = JobQueue(store)  # "restart"
    q2.register("work", handler)
    q2.start()
    try:
        deadline = time.time() + 10
        while status(store, jid)["status"] != "done" and time.time() < deadline:
            time.sleep(0.05)
    finally:
        q2.stop()
    assert status(store, jid)["status"] == "done"
    assert done_units == {2, 3, 4}  # finished units were not redone


def test_cancel_and_pause_take_effect_at_checkpoints(q, store):
    def handler(ctx):
        store.x("UPDATE jobs SET status=? WHERE id=?", ctx.payload["to"], ctx.job["id"])  # user clicks mid-run
        ctx.progress(0.5, "half way")

    q.register("work", handler)
    c = q.enqueue("work", 1, 1, {"to": "cancelling"})
    p = q.enqueue("work", 1, 2, {"to": "pausing"})
    q.run_until_idle()
    assert status(store, c)["status"] == "cancelled"
    assert status(store, p)["status"] == "paused"
    q.resume(p)
    assert status(store, p)["status"] == "queued"


def test_transient_errors_retry_then_fail(q, store):
    calls = []

    def flaky(ctx):
        calls.append(1)
        if len(calls) < 3:
            raise TransientError("model server restarting")

    q.register("flaky", flaky, max_attempts=3)
    j = q.enqueue("flaky")
    q.run_until_idle()
    assert status(store, j)["status"] == "done" and len(calls) == 3

    q.register("broken", lambda ctx: (_ for _ in ()).throw(TransientError("down")), max_attempts=2)
    j2 = q.enqueue("broken")
    q.run_until_idle()
    row = status(store, j2)
    assert row["status"] == "failed" and "down" in row["error"] and row["attempts"] == 2


def test_deferred_job_waits_then_resumes(q, store):
    state = {"n": 0}

    def quota(ctx):
        state["n"] += 1
        if state["n"] == 1:
            raise Deferred("quota used up", time.time() + 3600)

    q.register("upload", quota)
    j = q.enqueue("upload")
    q.run_until_idle()
    assert status(store, j)["status"] == "waiting"
    q.run_until_idle()
    assert status(store, j)["status"] == "waiting"  # not before the reset time
    store.x("UPDATE jobs SET payload='{\"not_before\": 0}' WHERE id=?", j)
    q.run_until_idle()
    assert status(store, j)["status"] == "done"


def test_heavy_models_never_resident_together(q):
    log = []
    q.register("translate", lambda ctx: log.append("translate"), resource="llm")
    q.register("narrate", lambda ctx: log.append("narrate"), resource="tts")
    q.register_releaser("llm", lambda: log.append("unload llm"))
    q.register_releaser("tts", lambda: log.append("unload tts"))
    q.enqueue("translate", 1, 1)
    q.enqueue("translate", 1, 2)
    q.enqueue("narrate", 1, 1)
    q.enqueue("translate", 1, 3)
    q.run_until_idle()
    assert log == ["translate", "translate", "unload llm", "narrate", "unload tts", "translate"]

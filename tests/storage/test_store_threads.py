"""The store is shared by background jobs (a worker thread) and pages (FastAPI's thread pool) at the same time."""

import threading
from datetime import datetime, timedelta

from tri_planner.planning.activity import Activity
from tri_planner.storage.store import Store

THREADS = 4
ROUNDS = 150


def activity(n: int) -> Activity:
    return Activity("test", f"a{n}", "run", "running", None, datetime(2027, 1, 4, 7) + timedelta(hours=n), 1800.0)


def test_the_store_survives_reads_and_writes_from_several_threads(tmp_path):
    store = Store(tmp_path / "t.db")
    for n in range(20):
        store.save_activity(activity(n), fit=b"fit")
    errors: list[BaseException] = []
    start = threading.Barrier(THREADS)

    def hammer(t: int) -> None:
        start.wait()
        try:
            for i in range(ROUNDS):
                n = (t * ROUNDS + i) % 20
                assert store.activity_fit("test", f"a{n}") == b"fit"
                assert len(store.first_days()) == 1
                assert len(store.activities("test")) >= 20
                if i % 5 == 0:
                    store.set_state(f"thread-{t}", str(i))
                    assert store.state(f"thread-{t}") == str(i)
                    store.save_activity(activity(100 + t * ROUNDS + i))
        except BaseException as e:  # noqa: BLE001 - reported below with the thread's failure
            errors.append(e)

    threads = [threading.Thread(target=hammer, args=(t,)) for t in range(THREADS)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(store.activities("test")) == 20 + THREADS * ROUNDS // 5
    store.close()


def test_a_transaction_is_not_interleaved_with_another_threads_writes(tmp_path):
    store = Store(tmp_path / "t.db")
    inside, release = threading.Event(), threading.Event()

    def writer() -> None:
        inside.wait()
        store.set_state("other", "x")  # waits for the transaction below instead of joining it
        release.set()

    thread = threading.Thread(target=writer)
    thread.start()
    try:
        with store.db:
            store.db.execute("insert into state (name, value) values ('mine', '1')")
            inside.set()
            assert not release.wait(0.2)
            raise RuntimeError("roll back")
    except RuntimeError:
        pass
    thread.join()

    assert store.state("mine") is None
    assert store.state("other") == "x"
    store.close()

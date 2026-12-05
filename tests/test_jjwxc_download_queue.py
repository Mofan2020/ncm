"""晋江的下载队列。

要钉住的是那几件「测试绿了但用户看不到」的事：

* 下载是**排队**跑的，不是「下完再返回」——一本���就是几十上百个章节请求，
  同步下的话界面一直空着，用户既看不到进度也停不掉。
* 队列状态里带「下到第几章、共几章」，界面才画得出进度。
* 停得下来：取消之后那个任务变成 ``cancelled``，不会接着往下下。
* VIP 章节记成跳过，不算下载成功的那一章。
"""
from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from src.core.jjwxc_download import JjwxcDownloadQueue


class FakeDownloader:
    """假下载器：按章节数报进度，不发网络请求。"""

    instances: list[FakeDownloader] = []

    def __init__(self, client=None, *, root) -> None:
        self.root = Path(root)
        self.cancelled = False
        self.chapters = 6
        self.vip = 2
        self._cancel = threading.Event()
        FakeDownloader.instances.append(self)

    def cancel(self) -> None:
        self.cancelled = True
        self._cancel.set()

    def download(self, novel_id, *, on_progress=None, single_file=True):
        for index in range(1, self.chapters + 1):
            if self._cancel.is_set():
                break
            if on_progress is not None:
                on_progress({"novel_id": str(novel_id), "index": index,
                             "total": self.chapters, "path": "",
                             "status": "downloading"})
            time.sleep(0.01)
        return {
            "ok": True,
            "path": str(self.root / "book.txt"),
            "chapters": self.chapters - self.vip,
            "skipped_vip": self.vip,
            "total": self.chapters,
            "title": "某书",
            "author": "某人",
        }


@pytest.fixture(autouse=True)
def _fake_downloader(monkeypatch):
    """把队列里造的那个真下载器换成假的。"""
    FakeDownloader.instances = []
    monkeypatch.setattr("src.core.jjwxc_download.JjwxcDownloader",
                        FakeDownloader)
    yield


def _wait_for(queue, want, timeout=5.0):
    """等到队列里所有任务都进了想要的���态。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = queue.status()
        if all(task["status"] in want for task in state["tasks"]):
            return state
        time.sleep(0.02)
    return queue.status()


def test_a_download_is_queued_and_runs_in_the_background(tmp_path):
    """点「下载」之后要马上去做下载，不该卡在桥接调用上。"""
    queue = JjwxcDownloadQueue()
    result = queue.enqueue("123", title="某书", author="某人", root=tmp_path)
    assert result["success"] is True
    assert result["id"] == 0

    # 还没下完就得能查到队列状态——这正是「不阻塞」的意思。
    state = queue.status()
    assert state["tasks"], "队列里应该有任务"
    assert state["tasks"][0]["title"] == "某书"

    state = _wait_for(queue, {"done"})
    assert state["tasks"][0]["status"] == "done"
    assert state["tasks"][0]["chapters"] == 4
    assert state["tasks"][0]["skipped_vip"] == 2
    assert state["done"] == 1


def test_the_queue_reports_which_chapter_it_is_on(tmp_path):
    """进度要能看出下到第几章。"""
    queue = JjwxcDownloadQueue()
    queue.enqueue("123", root=tmp_path)
    seen: list[int] = []
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        state = queue.status()
        task = state["tasks"][0]
        if task["index"]:
            seen.append(task["index"])
        if task["status"] == "done":
            break
        time.sleep(0.01)
    assert seen, "进度里的章节号应该在动"
    assert max(seen) > 1, "只报一章说明进度没跟着走"
    assert queue.status()["tasks"][0]["total"] == 6


def test_a_download_can_be_cancelled(tmp_path):
    """停得下来，而且停了之后那个任务标成 cancelled。"""
    queue = JjwxcDownloadQueue()
    queue.enqueue("123", root=tmp_path)
    time.sleep(0.05)
    stopped = queue.cancel()
    assert stopped >= 1

    state = _wait_for(queue, {"cancelled", "done"})
    task = state["tasks"][0]
    assert task["status"] == "cancelled"
    # 取消之后不该再接着下。
    assert FakeDownloader.instances[0].cancelled is True


def test_clearing_drops_the_finished_tasks(tmp_path):
    """清掉已结束的，剩下的不动。"""
    queue = JjwxcDownloadQueue()
    queue.enqueue("123", root=tmp_path)
    _wait_for(queue, {"done"})
    removed = queue.clear()
    assert removed == 1
    assert queue.status()["tasks"] == []


def test_the_finish_callback_receives_the_finished_task(tmp_path):
    """下完要有人通知：下载记录就靠这个回调写进本地库。"""
    queue = JjwxcDownloadQueue()
    seen: list[dict] = []
    queue.set_finish_callback(seen.append)
    queue.enqueue("123", title="某书", root=tmp_path)
    _wait_for(queue, {"done"})
    time.sleep(0.1)
    assert seen, "下完了要回调一次"
    assert seen[0]["novel_id"] == "123"
    assert seen[0]["path"].endswith("book.txt")


def test_a_task_without_a_book_id_is_refused(tmp_path):
    """没有小说编号的任务不入队。"""
    queue = JjwxcDownloadQueue()
    result = queue.enqueue("", root=tmp_path)
    assert result["success"] is False
    assert queue.status()["tasks"] == []

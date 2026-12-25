# -*- coding: utf-8 -*-
"""检查更新：不联网，用假的返回值检验版本比较、备用办法和界面提示。"""
import json
import time

import pytest

from ecsuite import __version__, updates
from ecsuite.ui.update_check import UpdateDialog
from ecsuite.ui.widgets import Msg
from test_cv_map import wait, win  # noqa: F401  win 是 fixture

BODY = json.dumps({"tag_name": "v99.1.0", "body": "## 新增\r\n- 某功能", "published_at": "2027-01-02T03:04:05Z",
                   "html_url": "https://example.com/x"}).encode()


@pytest.mark.parametrize("a, b, res", [("1.10.0", "1.9.0", True), ("v1.9.1", "1.9.0", True), ("1.9.0", "1.9.0", False),
                                       ("1.9", "1.9.0", False), ("1.8.9", "1.9.0", False), ("2.0", "1.99.9", True)])
def test_is_newer(a, b, res):
    assert updates.is_newer(a, b) is res


def test_fetch_from_api():
    r = updates.fetch_latest(lambda url, accept: (url, BODY))
    assert (r.version, r.notes, r.date) == ("99.1.0", "## 新增\n- 某功能", "2027-01-02")
    assert r.url == "https://github.com/TDChouQ/ECSuite/releases/tag/v99.1.0"      # 不用接口给的网址
    assert updates.Release.from_json(r.to_json()) == r


def test_fetch_falls_back_to_redirect():
    def opener(url, accept):
        if "api." in url:
            raise OSError("403")
        return "https://github.com/TDChouQ/ECSuite/releases/tag/v99.2.0", b""
    assert updates.fetch_latest(opener).version == "99.2.0"


def test_fetch_offline_or_garbage():
    def offline(url, accept):
        raise OSError("no network")
    with pytest.raises(updates.UpdateError, match="连不上"):
        updates.fetch_latest(offline)
    with pytest.raises(updates.UpdateError):
        updates.fetch_latest(lambda url, accept: ("https://github.com/login", b"<html>"))
    for bad in ("", None, "{}", "[1]", '{"version": "../x"}'):
        assert updates.Release.from_json(bad) is None


@pytest.fixture
def up(win, qapp):  # noqa: F811
    u = win.updater
    u.calls = 0

    def serve(res):
        def fetch():
            u.calls += 1
            if isinstance(res, Exception):
                raise res
            return res
        u._fetch = fetch
    u.serve = serve
    u.run = lambda manual: (u.check(manual), wait(qapp, lambda: not u._busy))
    return u


NEW = updates.Release("99.1.0", "- 某功能", "2027-01-02")


def test_window_does_not_check_by_itself(up):
    assert up.calls == 0 and not up.timer.isActive() and up.bar.isHidden()


def test_auto_check_shows_banner_and_notifies_once(up, win, monkeypatch):  # noqa: F811
    sent = []
    monkeypatch.setattr(win, "_notify", lambda *a: sent.append(a))
    up.serve(NEW)
    Msg.history.clear()
    up.run(False)
    assert not up.bar.isHidden() and "99.1.0" in up.banner.label.text() and "99.1.0" in up.bt_check.text()
    up.run(False)
    assert len(sent) == 1 and not Msg.history                 # 自动检查不弹窗


def test_auto_check_is_silent_when_offline_or_current(up):
    Msg.history.clear()
    up.serve(updates.UpdateError("连不上"))
    up.run(False)
    assert up.settings.value("update/last_check") is None      # 没查到，之后还会重试
    up.serve(updates.Release(__version__))
    up.run(False)
    assert up.bar.isHidden() and not Msg.history


def test_once_a_day_and_switch(up, qapp):
    up.serve(updates.Release(__version__))
    up.tick()
    wait(qapp, lambda: not up._busy)
    up.tick()
    assert up.calls == 1 and not up._busy
    up.settings.setValue("update/last_check", time.time() - 25 * 3600)
    up.set_auto(False)
    up.tick()
    assert up.calls == 1 and not up._busy
    up.set_auto(True)
    up.tick()
    wait(qapp, lambda: not up._busy)
    assert up.calls == 2


def test_skip_version(up):
    up.serve(NEW)
    up.run(False)
    up.skip()
    assert up.bar.isHidden() and up.bt_check.text() == "检查更新"
    up.run(False)
    assert up.bar.isHidden()
    up.serve(updates.Release("99.1.1"))                         # 再新的一版照常提示
    up.run(False)
    assert not up.bar.isHidden()


def test_cached_release_shown_at_start(up):
    up.settings.setValue("update/latest", NEW.to_json())
    up.settings.setValue("update/last_check", time.time())
    up.serve(NEW)
    up.start()
    up.timer.stop()
    assert not up.bar.isHidden() and up.calls == 0


def test_manual_check_and_dialog(up, win, monkeypatch):  # noqa: F811
    opened = []
    monkeypatch.setattr("PyQt5.QtGui.QDesktopServices.openUrl", lambda url: opened.append(url.toString()) or True)
    Msg.history.clear()
    up.serve(updates.UpdateError("连不上 GitHub"))
    up.run(True)
    up.serve(updates.Release(__version__))
    up.run(True)
    assert [h[0] for h in Msg.history] == ["warn", "info"]
    up.serve(NEW)
    up.run(True)
    d = UpdateDialog(NEW, True, win)
    assert "某功能" in d.notes.toPlainText()
    d.cb_auto.setChecked(False)
    d._done("open")
    up.finish_dialog(d)
    assert opened == [NEW.url] and up.auto is False
    win._sync_tray_menu()
    assert not win.act_update.isChecked()


def test_manual_click_during_auto_check(up, qapp):
    Msg.history.clear()
    up.serve(updates.Release(__version__))
    up.check(False)
    up.check(True)
    wait(qapp, lambda: not up._busy)
    assert up.calls == 1 and [h[0] for h in Msg.history] == ["info"]

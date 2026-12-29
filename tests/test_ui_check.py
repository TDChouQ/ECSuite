# -*- coding: utf-8 -*-
"""界面测试（offscreen）：EIS 拟合页的“核对”标签页、“活化能”页。"""
import zipfile

import numpy as np
import pytest

from ecsuite.core import eis_check
from test_eis_check import F, cell
from test_ui_fit import idle, wait, win  # noqa: F401


def _write(tmp_path, name, z):
    p = tmp_path / f"{name}.txt"
    np.savetxt(p, np.c_[F, z.real, z.imag], delimiter="\t")
    return p


def test_check_tab_kk_drt_export_and_stale(win, qapp, tmp_path):  # noqa: F811
    fit, tab = win.fit_page, win.fit_page.check_tab
    win.show_page("fit")
    fit.tabs.setCurrentWidget(tab)
    assert not tab.bt_kk.isEnabled() and not tab.bt_drt.isEnabled()
    bad = cell()
    bad[30] *= 1.08
    paths = [_write(tmp_path, "cell_25C", cell()), _write(tmp_path, "cell_35C", bad), _write(tmp_path, "x", cell(10, 25))]
    fit.load_from_paths(paths)
    assert tab.bt_kk.isEnabled() and not tab.bt_drt.isEnabled()

    fit.run_kk()
    wait(qapp, idle(fit))
    assert [r.level for r in fit.kk] == [eis_check.OK, eis_check.BAD, eis_check.OK]
    assert tab.tbl_all.rowCount() == 3 and tab.tbl_all.item(1, 2).text() == eis_check.BAD
    tab.tbl_all.setCurrentCell(1, 0)                              # 点这里和点左边的谱列表是一回事
    assert fit._current_pos == 1 and "残差偏大" in tab.lb_cur.text() and not tab.canvas.isHidden()

    fit.cb_template.setCurrentIndex(fit.cb_template.findData("double_wo"))
    fit.fit_batch_or_stop()
    wait(qapp, idle(fit))
    assert fit.kk is not None and fit.drt_cmp is None and tab.bt_drt.isEnabled()
    fit.run_drt_compare()
    wait(qapp, idle(fit))
    assert set(fit.drt_cmp.tables) == {0, 1, 2} and "Rsei" in tab.tbl_all.item(0, 4).text()
    assert tab.tbl_cmp.rowCount() == 2 and not tab.tbl_cmp.isHidden()

    out = tmp_path / "o.zip"
    fit.export_zip(out)
    wait(qapp, idle(fit))
    with zipfile.ZipFile(out) as z:
        assert any(n.endswith("check/数据核对.xlsx") for n in z.namelist())
    win.apply_theme("dark")
    win.apply_theme("light")

    # 送去求活化能：温度从文件名认，认不出的留空并提醒
    fit.send_arrhenius()
    arr = win.arr_page
    assert win.current == "arrhenius" and arr.names() == ["Rsei", "Rct"]
    assert [arr.table.item(i, 0).text() for i in range(3)] == ["25", "35", ""] and "认不出温度" in arr.banner.label.text()
    assert float(arr.table.item(0, 1).text()) == pytest.approx(20, rel=0.05)

    # 重新拟合一条：DRT 对照作废，KK 仍有效；删掉一条：KK 跟着删；重新导入：全部作废
    win.show_page("fit")
    fit.fit_current()
    wait(qapp, idle(fit))
    assert fit.drt_cmp is None and fit.kk is not None
    fit._select_spectrum(0)
    fit.remove_current_spectrum()
    assert [r.level for r in fit.kk] == [eis_check.BAD, eis_check.OK] and tab.tbl_all.item(0, 2).text() == eis_check.BAD
    fit.load_from_paths(paths[:1])
    assert fit.kk is None and tab.tbl_all.rowCount() == 0


def test_arrhenius_page(win, qapp, tmp_path):  # noqa: F811
    from ecsuite.ui.widgets import Msg
    p = win.arr_page
    win.show_page("arrhenius")
    p.run()
    assert "请先填写" in Msg.history[-1][-1] and not p.bt_save.isEnabled()

    t = np.array([5.0, 15, 25, 35, 45])
    r1, r2 = (np.exp(ea * 1000 / 8.314462618 / (t + 273.15) - k) for ea, k in ((40, 13), (60, 20)))
    p.table.setCurrentCell(0, 0)
    p.paste("T\tRsei\tRct\n" + "\n".join(f"{a:g}\t{b:.8g}\t{c:.8g}" for a, b, c in zip(t, r1, r2)) + "\n")
    assert p.names() == ["Rsei", "Rct"]
    p.run()
    assert [round(q.ea, 2) for q in p.results] == [40, 60] and "60.00 ± 0.00" in p.txt.toPlainText()
    p.cb_form.setCurrentIndex(p.cb_form.findData("T/R"))           # 换写法：直接重算
    assert p.results[1].ea == pytest.approx(62.5, abs=0.2)
    p.save(str(tmp_path / "ea.xlsx"))
    assert (tmp_path / "ea.xlsx").is_file() and (tmp_path / "ea.png").is_file()

    p.table.item(0, 1).setText("abc")                              # 改了数据：旧结果清掉
    assert not p.results and not p.bt_save.isEnabled()
    p.run()
    assert "不是数字" in Msg.history[-1][-1]
    p.table.item(0, 1).setText("")                                 # 缺一个电阻：只少一个点
    p.run()
    assert [len(q.t_c) for q in p.results] == [4, 5]
    p.table.item(1, 0).setText("")
    p.run()
    assert "没有填温度" in Msg.history[-1][-1]
    p.clear()
    assert p.table.item(0, 0) is None

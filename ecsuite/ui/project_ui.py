# -*- coding: utf-8 -*-
"""主窗口的工程菜单与控制器：新建、打开、保存、另存为、最近打开、缺失文件重定位。"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Callable, Optional

from PyQt5 import QtCore, QtGui, QtWidgets
from PyQt5.QtCore import Qt

from ..core import figio
from ..core.project_file import (
    EXT,
    FileRegistry,
    ProjectError,
    build_project,
    load_project,
    resolve_files,
    sanitize_json,
    save_project,
)
from .instrument import BATTERY_INSTRUMENTS, DOMAINS, INSTRUMENTS
from .pages.cycler_page import VIEW_KEYS as CYCLER_VIEWS
from .widgets import Msg, NavButton

MAX_RECENT = 8
PAGE_ORDER = ("cycler", "fit", "cv", "eis", "drt", "diffusion", "arrhenius")
PAGE_LABELS = {
    "cycler": "充放电分析",
    "fit": "EIS 拟合",
    "cv": "CV 分段导出",
    "eis": "原位 EIS 分段",
    "drt": "DRT 分析",
    "diffusion": "扩散系数计算",
    "arrhenius": "活化能",
}


def _collect_fids(obj: Any, known: set[str], out: set[str]) -> None:
    """递归找出页面状态字典里引用到的全部文件编号（f1、f2…）。"""
    if isinstance(obj, str):
        if obj in known:
            out.add(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            _collect_fids(v, known, out)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            _collect_fids(v, known, out)


class ProjectController(QtCore.QObject):
    """管理工程文件的界面交互，持有主窗口引用。"""

    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.current_path: Optional[str] = None
        self._pick_relocate_dir_fn: Optional[Callable[[str], str]] = None  # 供测试替换文件夹选择框
        self._missing: list[str] = []               # 打开时没找到、被跳过的数据文件
        self._saved: Optional[str] = None           # 上次保存（或刚打开）时各页内容，用来判断有没有改动
        self._snap_timer = QtCore.QTimer(self, interval=300, timeout=self._snapshot_when_ready)

        self.bt_project = NavButton("工程", "project", checkable=False)
        self.bt_project.setToolTip("打开、保存或新建分析工程（.ecsproj）")
        self.bt_project.clicked.connect(self._show_menu)

        # 快捷键（窗口范围有效）
        self.sc_open = QtWidgets.QShortcut(QtGui.QKeySequence("Ctrl+O"), win, activated=self.open_dialog)
        self.sc_save = QtWidgets.QShortcut(QtGui.QKeySequence("Ctrl+S"), win, activated=self.save)
        self.sc_save_as = QtWidgets.QShortcut(QtGui.QKeySequence("Ctrl+Shift+S"), win, activated=self.save_as)

    @property
    def name(self) -> str:
        return Path(self.current_path).stem if self.current_path else ""

    # ---------------------------------------------------------------- 菜单与最近打开
    def recent_files(self) -> list[str]:
        raw = self.win.settings.value("project/recent", "") or "[]"
        try:
            items = json.loads(raw)
        except Exception:
            return []
        if not isinstance(items, list):
            return []
        out: list[str] = []
        seen: set[str] = set()
        for p in items:
            if not isinstance(p, str) or not p.strip():
                continue
            norm = os.path.normpath(p)
            key = os.path.normcase(os.path.abspath(norm))
            if key not in seen:
                seen.add(key)
                out.append(norm)
        return out[:MAX_RECENT]

    def _add_recent(self, path: str) -> None:
        norm = os.path.normpath(os.path.abspath(path))
        key = os.path.normcase(norm)
        rest = [p for p in self.recent_files() if os.path.normcase(os.path.abspath(p)) != key]
        updated = [norm] + rest
        self.win.settings.setValue("project/recent", json.dumps(updated[:MAX_RECENT], ensure_ascii=False))

    def build_menu(self) -> QtWidgets.QMenu:
        menu = QtWidgets.QMenu(self.win)
        act_open = menu.addAction("打开工程…\tCtrl+O")
        act_open.triggered.connect(self.open_dialog)
        act_save = menu.addAction("保存工程\tCtrl+S")
        act_save.triggered.connect(self.save)
        act_save_as = menu.addAction("另存为…\tCtrl+Shift+S")
        act_save_as.triggered.connect(self.save_as)
        menu.addSeparator()

        sub = menu.addMenu("最近打开")
        recent = self.recent_files()
        if not recent:
            empty = sub.addAction("（无）")
            empty.setEnabled(False)
        else:
            for p in recent:
                exists = os.path.isfile(p)
                label = Path(p).stem
                parent_name = Path(p).parent.name
                text = f"{label}  —  {parent_name}" if parent_name else label
                act = sub.addAction(text)
                act.setToolTip(p)
                act.setEnabled(exists)
                if exists:
                    act.triggered.connect(lambda _=False, fp=p: self.open_file(fp))

        act_new = menu.addAction("新建")
        act_new.triggered.connect(self.new_project)

        menu.addSeparator()
        fig = menu.addMenu("导出结果时另存论文图")
        on = figio.paper_formats()
        for f, text in (("pdf", "PDF（矢量，文字可编辑）"), ("svg", "SVG（矢量）")):
            act = fig.addAction(text)
            act.setCheckable(True)
            act.setChecked(f in on)
            act.toggled.connect(lambda state, fmt=f: self.win.set_paper_formats(
                [x for x in figio.FORMATS if (state if x == fmt else x in figio.paper_formats())]))
        fig.addSeparator()
        fig.addAction("单张图：在图上点右键，可以复制或保存").setEnabled(False)
        return menu

    def _show_menu(self) -> None:
        menu = self.build_menu()
        pos = self.bt_project.mapToGlobal(QtCore.QPoint(self.bt_project.width() + 4, 0))
        menu.exec_(pos)

    # ---------------------------------------------------------------- 有没有没保存的改动
    def _content(self) -> str:
        """各页要保存的内容（不含看图时的勾选和当前选中的是哪一个）；全空时是 "{}"。"""
        out = {}
        for key in PAGE_ORDER:
            st = self.win.pages[key].project_state(lambda p, kind=None: os.path.normcase(os.path.abspath(os.fspath(p))))
            if st is not None:
                out[key] = {k: v for k, v in st.items() if k not in ("current", "view_ui")}
        return json.dumps(sanitize_json(out), ensure_ascii=False, sort_keys=True)

    def _loading(self) -> bool:
        w = self.win.cv_page.loop_card.worker
        return (self.win.cycler_page._mode == "load" or self.win.fit_page._worker_mode == "load"
                or (w is not None and w.isRunning()))

    def _snapshot_when_ready(self) -> None:
        if not self._loading():                     # 工程的数据在后台读，读完才算“刚打开的样子”
            self._snap_timer.stop()
            self._saved = self._content()

    def dirty(self) -> bool:
        if self._snap_timer.isActive():
            return False
        now = self._content()
        return now != (self._saved if self._saved is not None else "{}")

    def _confirm_discard(self) -> bool:
        if not self.dirty():
            return True
        what = f"工程“{self.name}”有还没保存的改动" if self.current_path else "当前各页的数据还没有存成工程"
        return bool(Msg.ask(self.win, f"{what}，打开别的工程会把它们清掉。要继续吗？", "打开工程"))

    # ---------------------------------------------------------------- 忙检查
    def _check_not_busy(self, action_name: str) -> bool:
        if self.win._running() or self.win.cycler_page._mode or self.win.fit_page._worker_mode:
            Msg.warn(self.win, f"正在处理数据，请等待完成或先停止后再{action_name}。", "正在处理")
            return False
        return True

    # ---------------------------------------------------------------- 新建
    def new_project(self, confirm: bool = True) -> bool:
        if not self._check_not_busy("新建工程"):
            return False
        if confirm and not Msg.ask(self.win, "确定要新建工程并清空当前各页的数据吗？", "新建工程"):
            return False
        self.win.cycler_page._timer.stop()
        for key in PAGE_ORDER:
            self.win.pages[key].reset_project_state()
        self.current_path, self._missing, self._saved = None, [], None
        self._snap_timer.stop()
        self.win._sync_instrument_ui()
        self.win.set_status("已新建空白工程")
        return True

    # ---------------------------------------------------------------- 保存
    def save(self) -> bool:
        if self.current_path:
            return self.save_to(self.current_path)
        return self.save_as()

    def save_as(self) -> bool:
        start_dir = (
            os.path.dirname(self.current_path)
            if self.current_path
            else (self.win.settings.value("project/last_dir", "") or os.path.expanduser("~"))
        )
        default_name = os.path.basename(self.current_path) if self.current_path else f"未命名{EXT}"
        chosen, _ = QtWidgets.QFileDialog.getSaveFileName(
            self.win,
            "保存工程",
            os.path.join(start_dir, default_name),
            f"ECSuite 工程文件 (*{EXT})",
        )
        if not chosen:
            return False
        if not chosen.lower().endswith(EXT):
            chosen += EXT
        self.win.settings.setValue("project/last_dir", os.path.dirname(chosen))
        return self.save_to(chosen)

    def save_to(self, path: str | os.PathLike) -> bool:
        target = os.fspath(path)
        if not target.lower().endswith(EXT):
            target += EXT
        if self._loading():
            Msg.warn(self.win, "数据还在读取，读完再保存，否则存下来的工程会缺内容。", "正在读取")
            return False
        same = bool(self.current_path) and os.path.normcase(os.path.abspath(target)) == os.path.normcase(self.current_path)
        if same and self._missing:
            names = "、".join(self._missing[:5]) + (f" 等 {len(self._missing)} 个" if len(self._missing) > 5 else "")
            if not Msg.ask_switch(self.win, f"打开这个工程时没有找到：{names}。\n现在保存，这些文件和它们的设置会从工程里去掉。"
                                            "想留着的话，用“另存为”存成另一个工程。",
                                  yes_text="仍然保存", no_text="先不保存", title="有数据文件没找到"):
                return False
        reg = FileRegistry(target)
        pages_data: dict[str, dict[str, Any]] = {}
        QtWidgets.QApplication.setOverrideCursor(Qt.WaitCursor)      # 数据多时算校验值要一会儿
        try:
            for key in PAGE_ORDER:
                st = self.win.pages[key].project_state(reg.register)
                if st is not None:
                    pages_data[key] = st
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()
        data = build_project(
            target,
            domain=self.win.domain,
            instrument=self.win.instrument,
            battery_instrument=self.win.battery_instrument,
            page=getattr(self.win, "current", self.win.DOMAIN_HOME[self.win.domain]),
            cycler_view=self.win.cycler_page.view(),
            files=reg.files,
            pages=pages_data,
        )
        try:
            saved = save_project(target, data)
        except (ProjectError, OSError) as exc:
            Msg.error(self.win, f"保存工程失败：{exc}", "保存失败")
            return False

        self.current_path, self._missing = saved, []
        self._snap_timer.stop()
        self._saved = self._content()
        self._add_recent(saved)
        self.win._sync_instrument_ui()
        self.win.set_status(f"工程已保存：{os.path.basename(saved)}")
        return True

    # ---------------------------------------------------------------- 打开
    def open_dialog(self) -> bool:
        if not self._check_not_busy("打开工程"):
            return False
        start_dir = (
            os.path.dirname(self.current_path)
            if self.current_path
            else (self.win.settings.value("project/last_dir", "") or os.path.expanduser("~"))
        )
        chosen, _ = QtWidgets.QFileDialog.getOpenFileName(
            self.win,
            "打开工程",
            start_dir,
            f"ECSuite 工程文件 (*{EXT});;所有文件 (*.*)",
        )
        if not chosen:
            return False
        return self.open_file(chosen)

    def _pick_relocate_dir(self, project_path: str) -> str:
        start = os.path.dirname(os.path.abspath(project_path))
        return QtWidgets.QFileDialog.getExistingDirectory(self.win, "重新选择数据所在文件夹", start)

    @staticmethod
    def _format_file_issues(missing: list[dict], changed: list[dict]) -> str:
        lines: list[str] = []
        if missing:
            lines.append(f"以下 {len(missing)} 个数据文件（或文件夹）找不到：")
            for item in missing[:12]:
                lines.append(f"• {item['name']}（{item['path']}）")
            if len(missing) > 12:
                lines.append(f"… 另有 {len(missing) - 12} 项")
        if changed:
            if lines:
                lines.append("")
            lines.append(f"以下 {len(changed)} 个数据文件自上次保存后有变动（仍会继续打开）：")
            for item in changed[:12]:
                lines.append(f"• {item['name']}（{item['reason']}）")
            if len(changed) > 12:
                lines.append(f"… 另有 {len(changed) - 12} 项")
        return "\n".join(lines)

    def open_file(self, path: str | os.PathLike, *, relocate_dir: Optional[str] = None, record_recent: bool = True) -> bool:
        if not self._check_not_busy("打开工程"):
            return False
        proj_path = os.path.abspath(os.fspath(path))
        try:
            data = load_project(proj_path)
        except ProjectError as exc:
            Msg.error(self.win, str(exc), "无法打开工程")
            return False
        if not self._confirm_discard():
            return False

        extra_dirs = [relocate_dir] if relocate_dir else []
        res = resolve_files(data, proj_path, extra_dirs=extra_dirs)

        file_dialog_shown = False
        if res.missing or res.changed:
            msg_text = self._format_file_issues(res.missing, res.changed)
            file_dialog_shown = True
            if res.missing:
                title = "部分数据文件缺失或已变动" if res.changed else "部分数据文件缺失"
                want_reloc = Msg.ask_switch(
                    self.win,
                    msg_text,
                    yes_text="重新选择文件夹…",
                    no_text="跳过缺失文件",
                    title=title,
                )
                if want_reloc and (not Msg.silent or self._pick_relocate_dir_fn is not None):
                    picker = self._pick_relocate_dir_fn or self._pick_relocate_dir
                    chosen_dir = picker(proj_path)
                    if chosen_dir:
                        res = resolve_files(data, proj_path, extra_dirs=[chosen_dir])
            else:
                Msg.warn(self.win, msg_text, "数据文件已变动")

        self.win.cycler_page._timer.stop()

        # 切组、仪器和视图：全部不写入 QSettings，避免覆盖用户的默认设置
        top_notes: list[str] = []
        raw_dom = data.get("domain", "ec")
        dom = raw_dom if raw_dom in DOMAINS else "ec"
        if raw_dom not in DOMAINS:
            top_notes.append("分组设置无效，已用默认")

        raw_inst = data.get("instrument", "donghua")
        inst = raw_inst if raw_inst in INSTRUMENTS else "donghua"
        if raw_inst not in INSTRUMENTS:
            top_notes.append("电化学仪器设置无效，已用默认")

        raw_bat = data.get("battery_instrument", "land")
        bat = raw_bat if raw_bat in BATTERY_INSTRUMENTS else "land"
        if raw_bat not in BATTERY_INSTRUMENTS:
            top_notes.append("电池仪器设置无效，已用默认")

        raw_page = data.get("page")
        valid_pages = set(self.win.PAGES)
        if raw_page in valid_pages:
            target_page = raw_page
        else:
            target_page = self.win.DOMAIN_HOME[dom]
            if raw_page is not None:
                top_notes.append("页面设置无效，已用默认")

        raw_cview = data.get("cycler_view", CYCLER_VIEWS[0])
        if raw_cview in CYCLER_VIEWS:
            cview = raw_cview
        else:
            cview = CYCLER_VIEWS[0]
            top_notes.append("充放电视图无效，已用默认")

        self.win._suppress_settings_save = True
        try:
            self.win.set_instrument(inst, save=False)
            self.win.set_instrument(bat, save=False)
            self.win.set_domain(dom, save=False)

            all_fids = set((data.get("files") or {}).keys())
            changed_by_id = {c["id"]: c for c in res.changed}
            pages_raw = data.get("pages") or {}
            extra_notes: list[str] = list(top_notes)

            for key in PAGE_ORDER:
                page_obj = self.win.pages[key]
                st = pages_raw.get(key)
                if isinstance(st, dict):
                    p_notes = page_obj.load_project_state(st, res.paths) or []
                    ref_ids: set[str] = set()
                    _collect_fids(st, all_fids, ref_ids)
                    page_notices = list(p_notes)
                    for fid in sorted(ref_ids):
                        if fid in changed_by_id:
                            ch = changed_by_id[fid]
                            page_notices.append(f"数据文件有变动：{ch['name']}（{ch['reason']}）")
                    if page_notices:
                        if hasattr(page_obj, "log"):
                            for line in page_notices:
                                page_obj.log.append(f"[工程] {line}")
                        if hasattr(page_obj, "banner"):
                            html = "<b>工程提示</b>：" + "<br>".join(page_notices)
                            page_obj.banner.show_message(html, "warn")
                    for line in p_notes:
                        # 仅当不是单纯的缺失文件（已在上面弹窗里列出）时再汇总提示
                        if not (file_dialog_shown and "找不到" in line):
                            extra_notes.append(line)
                else:
                    page_obj.reset_project_state()

            self.win.cycler_page.show_view(cview)
            self.win.show_page(target_page, save=False)
        finally:
            self.win._suppress_settings_save = False

        self.current_path, self._missing = proj_path, [m["name"] for m in res.missing]
        self._saved = None
        self._snap_timer.start()
        if record_recent:
            self._add_recent(proj_path)
        self.win._sync_instrument_ui()
        self.win.set_status(f"已打开工程：{self.name}")

        if extra_notes:
            Msg.warn(self.win, "\n".join(extra_notes), "部分设置已调整")
        return True

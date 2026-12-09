# SPDX-License-Identifier: GPL-3.0-or-later
"""Add a tool to the central tool bench: the questions of `camcore tools add`
(tool_wizard.QUESTIONS) as a form. Suggestions follow the answers until a field is
edited; questions that do not apply to the kind are hidden."""
from __future__ import annotations

import json

from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit,
                               QVBoxLayout)

from ..tool_wizard import QUESTIONS, Session, tool_entry
from ..wizard import WizardError


class ToolWizardDialog(QDialog):
    def __init__(self, data: dict, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Add a tool to the tool bench")
        self.session = Session(json.loads(json.dumps(data)))
        v = QVBoxLayout(self)
        v.addWidget(QLabel("The tool goes into the central tool bench when you press <b>Save and push</b>."))
        form = QFormLayout()
        self.rows = {}                    # key -> [question, widget, message label, edited by the user]
        for q in QUESTIONS:
            if q.options:
                w = QComboBox()
                w.setEditable(True)
                w.currentTextChanged.connect(lambda _t, k=q.key: self._edited(k))
            else:
                w = QLineEdit()
                w.textEdited.connect(lambda _t, k=q.key: self._edited(k))
            msg = QLabel()
            msg.setStyleSheet("color: #b00020;")
            label = QLabel()
            label.setWordWrap(True)
            form.addRow(label, w)
            form.addRow("", msg)
            self.rows[q.key] = [q, w, msg, False, label]
        v.addLayout(form)
        self.buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        v.addWidget(self.buttons)
        self._refreshing = False
        self.refresh()

    def widget(self, key):
        return self.rows[key][1]

    def set_answer(self, key, text):
        """Answer a question as the user would (tests use this)."""
        w = self.widget(key)
        self.rows[key][3] = True
        if isinstance(w, QComboBox):
            w.setCurrentText(text)
        else:
            w.setText(text)
        self.refresh()

    def _edited(self, key):
        if not self._refreshing:
            self.rows[key][3] = True
            self.refresh()

    @staticmethod
    def _text(w):
        return w.currentText() if isinstance(w, QComboBox) else w.text()

    def refresh(self):
        self._refreshing = True
        s, ok = self.session, True
        s.a = {}
        for key, (q, w, msg, edited, label) in self.rows.items():
            show = ok and q.when(s)
            for x in (w, msg, label):
                x.setVisible(show)
            if not show:
                continue
            label.setText(q.text(s))
            if isinstance(w, QComboBox):
                opts = list(q.options(s))
                if [w.itemText(i) for i in range(w.count())] != opts:
                    text = self._text(w)
                    w.clear()
                    w.addItems(opts)
                    w.setCurrentText(text)
            if not edited:
                default = str(q.default(s))
                if self._text(w) != default:
                    w.setCurrentText(default) if isinstance(w, QComboBox) else w.setText(default)
            try:
                s.a[key] = q.parse(s)(self._text(w).strip())
                msg.clear()
            except WizardError as e:
                msg.setText(str(e))
                ok = False
        if ok:
            try:
                tool_entry(s)
            except WizardError as e:
                ok = False
                self.rows["name"][2].setText(str(e))
        self.buttons.button(QDialogButtonBox.Ok).setEnabled(ok)
        self._refreshing = False
        return ok

    def result_tool(self):
        """(name, tools.json entry) of the answers."""
        s = self.session
        return s.a["name"], tool_entry(s)

"""Native, per-user conversion settings. Each submitted batch holds its own policy."""
from __future__ import annotations

import time

from pydantic import ValidationError
from PySide6.QtCore import QSettings, QTimer, Qt
from PySide6.QtWidgets import QSlider, QSpinBox, QWidget
from shiboken6 import isValid

from format_core.scheduler import MAX_PARALLEL
from format_core.winload import Load, LoadMeter
from format_core.workbench import ResourceSettings
from .encoding import Choice
from .i18n import tr
from .widgets import frame, hbox, label, vbox

_KEY = "conversion/resourcesV1"


def load_resources(settings: QSettings) -> ResourceSettings:
    raw = settings.value(_KEY)
    if isinstance(raw, str):
        try:
            return ResourceSettings.model_validate_json(raw)
        except ValidationError:
            pass
    return ResourceSettings()


def _sample() -> Load:
    meter = LoadMeter(True)
    try:
        time.sleep(.4)  # Windows performance counters need two observations.
        return meter.sample()
    finally:
        meter.close()


class ResourceEditor(QWidget):
    def __init__(self, controller, settings: QSettings) -> None:
        super().__init__()
        self.setObjectName("resourceEditor")
        self.c = controller
        self.settings = settings
        self._updating = True
        self._dirty = False
        self._reading = False
        self._timer = QTimer(self)
        self._timer.setInterval(2000)
        self._timer.timeout.connect(self._read_load)
        layout = vbox(self, spacing=10)
        status = hbox()
        status.addWidget(label(tr("实时负载"), "sectionTitle"))
        status.addStretch(1)
        self.load = label(tr("正在采样…"), "muted")
        self.load.setObjectName("resourceLoad")
        status.addWidget(self.load)
        layout.addLayout(status)
        batch = frame("source")
        row = hbox(batch, (15, 11, 15, 13), 14)
        layout.addWidget(batch)
        for key, title in (("priority", tr("转换优先级")), ("parallel", tr("批次并发")), ("gpuParallel", tr("GPU 并发"))):
            column = vbox(spacing=6)
            column.addWidget(label(title, "fileName"))
            choice = Choice(key, title, self._changed)
            setattr(self, key, choice)
            column.addWidget(choice)
            row.addLayout(column, 1)
        self.cpu = self._percent(layout, "cpuLimit", tr("CPU 占用上限"),
                                 tr("100% 表示不限。优先级和 CPU 上限仅适用于本批次的音视频转换与合并进程。"))
        self.gpu = self._percent(layout, "gpuThreshold", tr("GPU 编码负载阈值"),
                                 tr("达到阈值或无法读取负载时，暂停追加 GPU 任务。单项仍可运行，已启动的任务不受影响。"))
        layout.addWidget(label(tr("更改从下一批生效。实际并发数会随 CPU、内存和 GPU 负载自动调整。"), "muted", True))
        layout.addStretch(1)
        self._set_values(self.c.resources)

    def _percent(self, layout, key, title, note):
        box = frame("source")
        body = vbox(box, (15, 11, 15, 12), 5)
        row = hbox()
        row.addWidget(label(title, "fileName"))
        row.addStretch(1)
        value = QSpinBox()
        value.setObjectName(key)
        value.setAccessibleName(title)
        value.setRange(1, 100)
        value.setSuffix("%")
        value.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
        value.setFixedWidth(80)
        value.setAlignment(Qt.AlignmentFlag.AlignCenter)
        row.addWidget(value)
        body.addLayout(row)
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setObjectName(key + "Slider")
        slider.setAccessibleName(title)
        slider.setRange(1, 100)
        slider.setMinimumHeight(22)
        slider.valueChanged.connect(value.setValue)
        value.valueChanged.connect(slider.setValue)
        value.valueChanged.connect(self._changed)
        body.addWidget(slider)
        body.addWidget(label(note, "muted", True))
        layout.addWidget(box)
        return value

    def _set_values(self, policy: ResourceSettings) -> None:
        self._updating = True
        priorities = ((tr("最低"), "idle"), (tr("低于正常"), "below_normal"),
                      (tr("正常"), "normal"), (tr("高于正常"), "above_normal"))
        slots = tuple((tr("最多 {count} 项", count=i) if i > 1 else tr("逐个转换"), i)
                      for i in range(1, MAX_PARALLEL + 1))
        self.priority.sync(priorities, policy.priority)
        self.parallel.sync(slots, policy.max_parallel)
        self.gpuParallel.sync(slots[:2], policy.gpu_parallel)
        self.cpu.setValue(policy.cpu_limit or 100)
        self.gpu.setValue(policy.gpu_threshold)
        self._updating = False

    def reset(self) -> None:
        self._set_values(ResourceSettings())
        self._changed()

    def _changed(self, _=None) -> None:
        if self._updating:
            return
        self.c.resources = ResourceSettings(
            priority=self.priority.currentData(), max_parallel=self.parallel.currentData(),
            gpu_parallel=self.gpuParallel.currentData(), gpu_threshold=self.gpu.value(),
            cpu_limit=self.cpu.value() if self.cpu.value() < 100 else 0)
        self._dirty = True

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._timer.start()
        self._read_load()

    def hideEvent(self, event) -> None:
        self._timer.stop()
        if self._dirty:
            self.settings.setValue(_KEY, self.c.resources.model_dump_json())
            self.settings.sync()
            if self.settings.status() == QSettings.Status.NoError:
                self._dirty = False
            else:
                self.c.message.emit("warn", tr("资源设置未能保存到本机，当前会话仍然有效。"))
        super().hideEvent(event)

    def _read_load(self) -> None:
        if not self._reading:
            self._reading = True
            self.c.submit(_sample, self._display_load)

    def _display_load(self, load, error) -> None:
        # Switching languages can destroy the settings dialog during sampling.
        if not isValid(self):
            return
        self._reading = False
        if not self.isVisible():
            return

        def metric(value):
            return tr("未报告") if value is None else f"{value:.0f}%"

        load = load or Load()
        self.load.setText(tr("CPU  {cpu}     内存  {memory}     GPU 编码  {gpu}",
                             cpu=metric(load.cpu), memory=metric(load.memory), gpu=metric(load.gpu_encode)))

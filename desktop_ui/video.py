"""Per-file advanced video options and live, explicitly approximate feedback."""
from __future__ import annotations

import math
from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (QAbstractSpinBox, QCheckBox, QDoubleSpinBox, QFrame, QSizePolicy,
                               QSlider, QSpinBox, QWidget)

from format_core.model import VIDEO_REQUEST_FIELDS
from .controller import Item
from .encoding import Choice
from .i18n import message, tr
from .widgets import button, hbox, label, size_label, vbox


_DIMENSIONS = {"4k": (3840, 2160), "1080p": (1920, 1080), "720p": (1280, 720)}
_FPS = (60, 30, 24)
_MB = 1_000_000


def _time_label(value: float | None) -> str:
    if value is None or not math.isfinite(value):
        return "—"
    if value < 10:
        return tr("{value} 秒", value=f"{max(0.1, value):.1f}")
    seconds = math.ceil(value)
    if seconds < 60:
        return tr("{value} 秒", value=seconds)
    if seconds < 3600:
        return tr("{minutes} 分 {seconds} 秒", minutes=seconds // 60, seconds=seconds % 60)
    return tr("{hours} 小时 {minutes} 分", hours=seconds // 3600, minutes=seconds // 60 % 60)


def _cpu_lines(choice: dict, done: bool, multiple: bool) -> tuple[str, str]:
    """Separate the scheduling target from workers that are still finishing earlier parts."""
    load, other = choice.get("load"), choice.get("other_load")
    target, active = choice["segments"], choice.get("active_segments")
    parts = choice.get("parts")
    live = "adjustments" in choice or parts is not None
    if load is None:
        usage = tr("CPU 负载未知")
    elif not live:
        usage = tr("启动时 CPU 负载 {load}%", load=f"{load:.0f}")
    elif done:
        usage = tr("末次 CPU 负载 {load}%", load=f"{load:.0f}")
    else:
        usage = tr("实时 CPU 负载 {load}%", load=f"{load:.0f}")
    main = [usage]
    detail = []
    fps = choice.get("measured_fps")
    if fps and math.isfinite(fps) and fps > 0:
        detail.append(tr("实测 {value} 帧/秒", value=f"{fps:.1f}"))
    if other is not None:
        detail.append(tr("其他任务占用 {load}%", load=f"{other:.0f}"))
    if limit := choice.get("core_limit"):
        detail.append(tr("限用 {limit} 个逻辑核心", limit=limit))
    if threads := choice.get("threads"):
        main.append(tr("每轨线程预算 {threads}", threads=threads) if multiple else tr("线程预算 {threads}", threads=threads))
    else:
        main.append(tr("编码器自动分配线程"))
    if (parts or target) > 1:
        main.append(tr("并行目标 {count} 段", count=target))
        if active and not done:
            detail.append(tr("正在编码 {count} 段", count=active))
        if parts:
            detail.append(tr("共 {count} 段", count=parts) if done else tr("预计共 {count} 段", count=parts))
    else:
        main.append(tr("整片转换"))
    if (changes := choice.get("adjustments")) is not None:
        main.append(tr("已调整 {count} 次", count=changes))
    return "  ·  ".join(main), "  ·  ".join(detail)


def gpu_caption(pipeline: dict) -> str:
    return {"gpu": tr("GPU 全流程"), "hybrid": tr("CPU + GPU 协同")}.get(pipeline.get("mode"), tr("视频加速"))


class _Integer(QSpinBox):
    def wheelEvent(self, event) -> None:
        event.ignore()


class _Decimal(QDoubleSpinBox):
    def wheelEvent(self, event) -> None:
        event.ignore()


class _Quality(QSlider):
    def wheelEvent(self, event) -> None:
        event.ignore()


def _number(name, caption, low, high, change, *, step=1, decimals=0):
    spin = _Decimal() if decimals else _Integer()
    spin.setObjectName(name)
    spin.setAccessibleName(caption)
    spin.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    if decimals:
        spin.setDecimals(decimals)
    spin.setRange(low, high)
    spin.setSingleStep(step)
    spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
    spin.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
    spin.setMinimumHeight(36)
    spin.valueChanged.connect(change)
    return spin


def _set_value(field, value) -> None:
    # Never rewrite digits or move the cursor while the user is typing.
    if field.value() != value:
        with QSignalBlocker(field):
            field.setValue(value)


def _field(row, caption, control, stretch=1):
    container = QWidget()
    box = vbox(container, spacing=4)
    title = label(caption, "muted")
    title.setBuddy(control)
    box.addWidget(title)
    box.addWidget(control)
    row.addWidget(container, stretch)
    return container


class VideoControls(QFrame):
    def __init__(self, item: Item, change):
        super().__init__()
        self.item, self.change = item, change
        self.setObjectName("videoControls")
        self.setProperty("role", "source")
        self._custom_size = self._custom_fps = False
        outer = vbox(self, (12, 6, 12, 10), 7)
        top = hbox(spacing=8)
        top.addWidget(label(tr("视频高级设置"), "fileName"))
        self.summary = label("", "muted", True)
        top.addWidget(self.summary, 1)
        self.reset = button(tr("重置"), "link", "videoReset", self._reset)
        self.reset.setAccessibleName(tr("重置视频高级设置"))
        top.addWidget(self.reset)
        self.toggle = button(tr("展开设置"), "link", "videoToggle")
        self.toggle.setCheckable(True)
        self.toggle.toggled.connect(self._expand)
        top.addWidget(self.toggle)
        outer.addLayout(top)

        # Keep live status visible even when advanced settings are collapsed.
        self.cpu_decision = label("", "fileName", True)
        self.cpu_decision.setObjectName("videoCpuDecision")
        self.cpu_decision.hide()
        outer.addWidget(self.cpu_decision)
        self.cpu_detail = label("", "muted", True)
        self.cpu_detail.setObjectName("videoCpuDetail")
        self.cpu_detail.hide()
        outer.addWidget(self.cpu_detail)
        self.gpu_pipeline = label("", "fileName", True)
        self.gpu_pipeline.setObjectName("videoGpuPipeline")
        self.gpu_pipeline.hide()
        outer.addWidget(self.gpu_pipeline)
        self.gpu_detail = label("", "muted", True)
        self.gpu_detail.setObjectName("videoGpuDetail")
        self.gpu_detail.hide()
        outer.addWidget(self.gpu_detail)
        self.resume_detail = label("", "muted", True)
        self.resume_detail.setObjectName("videoResume")
        self.resume_detail.setToolTip(tr("已完成的分段保存在输出目录的 .easyformat-resume 中，成功后自动清理。"))
        self.resume_detail.hide()
        outer.addWidget(self.resume_detail)
        self._gpu_hint = ""
        self._cpu_hint = ""
        self._multi_video = False

        self.body = QWidget()
        layout = vbox(self.body, spacing=8)
        outer.addWidget(self.body)
        first = hbox(spacing=12)
        layout.addLayout(first)
        self.mode = Choice("videoRateMode", tr("码率模式"), self._mode_changed)
        _field(first, tr("码率模式"), self.mode)
        self.bitrate = _number("videoBitrate", tr("目标视频码率，kbps"), 10, 1_000_000,
                               lambda n: change({"video_bitrate_kbps": n}), step=100)
        self.bitrate_box = _field(first, tr("每轨码率（kbps）"), self.bitrate)
        self.target = _number("videoTargetMB", tr("目标文件大小，MB"), 0.001, 99_999_999,
                              lambda n: change({"video_target_bytes": round(n * _MB)}), decimals=3)
        self.target.setToolTip(tr("包含音频和封装，1 MB = 1,000,000 字节"))
        self.target_box = _field(first, tr("文件大小（MB）"), self.target)
        self.quality_box = QWidget()
        quality = vbox(self.quality_box, spacing=4)
        self.quality_text = label("", "muted")
        quality.addWidget(self.quality_text)
        self.quality = _Quality(Qt.Orientation.Horizontal)
        self.quality.setObjectName("videoQuality")
        self.quality.setAccessibleName(tr("恒定质量，数值越小画质越高"))
        self.quality.setRange(1, 51)
        self.quality.setFixedHeight(36)
        self.quality.valueChanged.connect(lambda n: change({"video_quality": n}))
        quality.addWidget(self.quality)
        first.addWidget(self.quality_box, 1)
        self.preset = Choice("videoPreset", tr("编码预设"), lambda key: change({"video_preset": key}))
        _field(first, tr("编码预设"), self.preset)
        second = hbox(spacing=12)
        layout.addLayout(second)
        self.resolution = Choice("videoResolution", tr("输出分辨率"), self._resize)
        _field(second, tr("输出分辨率"), self.resolution)
        self.width_field = _number("videoWidth", tr("视频宽度"), 64, 8192, lambda n: change({"video_width": n}), step=2)
        self.height_field = _number("videoHeight", tr("视频高度"), 64, 8192, lambda n: change({"video_height": n}), step=2)
        dims = QWidget()
        dims_row = hbox(dims, spacing=4)
        dims_row.addWidget(self.width_field, 1)
        dims_row.addWidget(label("×", "muted"))
        dims_row.addWidget(self.height_field, 1)
        self.dims_box = _field(second, tr("宽 × 高（偶数）"), dims)
        self.fps = Choice("videoFrameRate", tr("帧率"), self._fps_changed)
        _field(second, tr("帧率"), self.fps)
        self.custom_fps = _number("videoFPS", tr("自定义帧率"), 1, 240,
                                  lambda n: change({"video_fps": n}), decimals=3)
        self.fps_box = _field(second, tr("自定义（fps）"), self.custom_fps)

        self.cpu_auto = QCheckBox(tr("智能分配线程和分段"))
        self.cpu_auto.setObjectName("videoCpuAuto")
        self.cpu_auto.setToolTip(tr("实时监测 CPU 负载。新分段按最新线程预算启动，已启动的编码器可调整可用逻辑核心数。"))
        self.cpu_auto.toggled.connect(lambda enabled: change({
            "video_cpu_auto": enabled or None, "video_threads": None, "video_segments": None,
        }))
        layout.addWidget(self.cpu_auto)
        self.cpu_fields = QWidget()
        cpu = hbox(self.cpu_fields, spacing=12)
        self.threads = _number("videoThreads", tr("CPU 编码线程数，0 为自动"), 0, 64,
                               lambda n: change({"video_threads": n or None}))
        self.threads.setSpecialValueText(tr("自动"))
        self.threads.setToolTip(tr("输入 1 到 64，输入 0 恢复自动分配。仅控制视频编码线程。"))
        _field(cpu, tr("CPU 编码线程数（0 为自动）"), self.threads)
        self.segments = Choice("videoSegments", tr("单文件分段并行"), lambda n: change({"video_segments": n}))
        _field(cpu, tr("单文件分段并行"), self.segments)
        layout.addWidget(self.cpu_fields)
        self.cpu_note = label("", "muted", True)
        self.cpu_note.setObjectName("videoCpuNote")
        layout.addWidget(self.cpu_note)

        metrics = hbox(spacing=10)
        outer.addLayout(metrics)
        self.metrics = {}
        for key in ("Size", "Savings", "Time", "Bitrate"):
            box = vbox(spacing=2)
            header, data = label("", "muted"), label("—", "fileName")
            data.setObjectName("videoEstimate" + key)
            self.metrics[key] = header, data
            box.addWidget(header)
            box.addWidget(data)
            metrics.addLayout(box, 1)
        self.note = label("", "muted", True)
        self.note.setObjectName("videoEstimateNote")
        outer.addWidget(self.note)
        self.toggle.setChecked(item.video_expanded)
        self._expand(item.video_expanded)

    def _expand(self, expanded: bool) -> None:
        self.item.video_expanded = expanded
        self.body.setVisible(expanded)
        self.reset.setVisible(expanded)
        self.toggle.setText(tr("收起设置") if expanded else tr("展开设置"))

    def _reset(self) -> None:
        self._custom_size = self._custom_fps = False
        changes = {**dict.fromkeys(VIDEO_REQUEST_FIELDS), "video_rate_mode": "smart"}
        if self.item.request.get("video_acceleration") == "cpu":
            changes["video_cpu_auto"] = True
        self.change(changes)

    def _source(self) -> dict:
        chosen = set(self.item.indices)
        return next((s for s in self.item.streams if s["index"] in chosen and
                     s["kind"] == "video" and not s.get("attached_pic")), {})

    def _mode_changed(self, mode: str) -> None:
        changes = dict(video_rate_mode=mode, video_bitrate_kbps=None, video_target_bytes=None, video_quality=None)
        req = self.item.request
        if mode in ("vbr", "cbr"):
            rate = req.get("video_bitrate_kbps") or round((self._source().get("bit_rate") or 0) / 1000)
            changes["video_bitrate_kbps"] = min(1_000_000, max(10, rate or 4000))
        elif mode == "size":
            size = ((self.item.media or {}).get("stamp") or {}).get("size") or 50 * _MB
            changes["video_target_bytes"] = min(99_999_999 * _MB, max(1000, size // 1000 * 1000))
        elif mode == "quality":
            changes["video_quality"] = 23
        self.change(changes)

    def _resize(self, key: str) -> None:
        self._custom_size = key == "custom"
        w, h = _DIMENSIONS.get(key, (None, None))
        if self._custom_size:
            source = self._source()
            w, h = (max(64, min(8192, int(self.item.request.get("video_" + name) or
                                            source.get(name) or default) // 2 * 2))
                    for name, default in (("width", 1920), ("height", 1080)))
        elif w:
            source = self._source()
            if (source.get("height") or 0) > (source.get("width") or 0):
                w, h = h, w
        self.change({"video_width": w, "video_height": h})

    def _fps_changed(self, key: str) -> None:
        self._custom_fps = key == "custom"
        fps = None
        if self._custom_fps:
            fps = self.item.request.get("video_fps") or self._source().get("avg_frame_rate") or 30
            fps = min(240.0, max(1.0, round(float(fps), 3)))
        elif key != "source":
            fps = float(key)
        self.change({"video_fps": fps})

    def sync(self, locked: bool, hardware_encoders: frozenset[str]) -> None:
        self.body.setEnabled(not locked)
        self.reset.setEnabled(not locked)
        req = self.item.request
        mode = req.get("video_rate_mode") or "smart"
        modes = {"smart": tr("智能控制体积"), "source": tr("跟随源码率"), "vbr": tr("可变码率 VBR"),
                 "cbr": tr("恒定码率 CBR"), "size": tr("目标文件大小"), "quality": tr("恒定质量")}
        self.mode.sync([(caption, key) for key, caption in modes.items()], mode)
        self.preset.sync([(tr("速度优先"), "fast"), (tr("均衡"), "balanced"), (tr("画质优先"), "quality")],
                         req.get("video_preset") or "balanced")
        self.bitrate_box.setVisible(mode in ("vbr", "cbr"))
        self.target_box.setVisible(mode == "size")
        self.quality_box.setVisible(mode == "quality")
        if mode in ("vbr", "cbr"):
            _set_value(self.bitrate, req["video_bitrate_kbps"])
        elif mode == "size":
            _set_value(self.target, req["video_target_bytes"] / _MB)
        elif mode == "quality":
            q = req.get("video_quality") or 23
            _set_value(self.quality, q)
            self.quality_text.setText(tr("质量 {quality}  ·  越小越清晰", quality=q))
        w, h = req.get("video_width"), req.get("video_height")
        resolution = "source"
        if w and h:
            match = next((k for k, pair in _DIMENSIONS.items() if pair in ((w, h), (h, w))), "custom")
            resolution = "custom" if self._custom_size else match
            _set_value(self.width_field, w)
            _set_value(self.height_field, h)
        self.resolution.sync([(tr("原始分辨率"), "source"), ("4K", "4k"), ("1080p", "1080p"),
                              ("720p", "720p"), (tr("自定义"), "custom")], resolution)
        self.dims_box.setVisible(resolution == "custom")
        fps = req.get("video_fps")
        key = ("custom" if self._custom_fps or fps not in _FPS else str(int(fps))) if fps else "source"
        self.fps.sync([(tr("原始帧率"), "source"), *((f"{n} fps", str(n)) for n in _FPS), (tr("自定义"), "custom")], key)
        self.fps_box.setVisible(key == "custom")
        if fps:
            _set_value(self.custom_fps, fps)
        summary = [modes[mode], f"{w}×{h}" if w else tr("原始分辨率"), f"{fps:g} fps" if fps else tr("原始帧率")]
        self._sync_cpu(req, summary)
        # A verified encoder cannot guarantee GPU decoding for this particular source.
        self._gpu_hint = ""
        if self.item.ready and any(track.get("encoder") in hardware_encoders
                                   for output in self.item.plan["outputs"] for track in output["tracks"]):
            self._gpu_hint = tr("转换时将尝试 GPU 全流程加速。若素材或滤镜不兼容，将由 CPU 协助处理。")
        self.summary.setText("  ·  ".join(summary))
        self.update_estimate()

    def _sync_cpu(self, req: dict, summary: list[str]) -> None:
        cpu = req.get("video_acceleration") == "cpu"
        auto = cpu and bool(req.get("video_cpu_auto"))
        self.cpu_auto.setVisible(cpu)
        with QSignalBlocker(self.cpu_auto):
            self.cpu_auto.setChecked(auto)
        self.cpu_fields.setVisible(cpu and not auto)
        self._multi_video = False
        if cpu:
            threads, segments = req.get("video_threads"), req.get("video_segments")
            _set_value(self.threads, threads or 0)
            self.segments.sync([(tr("不分段"), None), *((tr("{count} 段", count=n), n) for n in range(2, 9))], segments)
            if threads:
                summary.append(tr("{count} 线程", count=threads))
            if segments:
                summary.append(tr("{count} 段并行", count=segments))
            if auto:
                summary.append(tr("智能分配"))
                note = (tr("按时长和分辨率规划分段，实时监测 CPU 负载。新分段按最新线程预算启动，"
                        "已开始的任务可调整可用核心数。"))
                selected = set(self.item.indices)
                videos = [s for s in self.item.streams if s["kind"] == "video" and not s.get("attached_pic")
                          and s["index"] in selected]
                self._multi_video = len(videos) > 1
                if req.get("video_fps") or self._multi_video:
                    note = tr("调整帧率或选择多条视频轨时将整片转换。编码线程数保持不变，按实时 CPU 负载调整可用逻辑核心数。")
            elif segments and threads and threads < segments:
                note = tr("并行处理 {segments} 段至少需要 {segments} 个编码线程。请增加线程数或输入 0 自动分配。",
                          segments=segments)
            elif segments and req.get("video_fps"):
                note = tr("分段并行需要保留原始帧率。请选择「原始帧率」或关闭分段。")
            else:
                note = tr("分段仅支持单条固定帧率视频轨，需保留原始帧率。各段分摊编码线程，内存占用可能增加。")
        else:
            note = tr("将视频加速设为「CPU 软件编码」，可智能分配或手动设置线程和分段。")
        self._cpu_hint = note

    def _show_decision(self, choice: dict | None, pipeline: dict | None) -> None:
        main, detail = _cpu_lines(choice, self.item.status == "done", self._multi_video) if choice else ("", "")
        route, gpu_detail = "", self._gpu_hint
        if pipeline and pipeline.get("summary"):
            route = f"{gpu_caption(pipeline)}  ·  {message(pipeline['summary'])}"
            gpu_detail = message(pipeline.get("reason") or "")
        for widget, value in ((self.cpu_decision, main), (self.cpu_detail, detail),
                              (self.gpu_pipeline, route), (self.gpu_detail, gpu_detail)):
            if widget.text() != value:
                widget.setText(value)
            if widget.isHidden() == bool(value):
                widget.setVisible(bool(value))
        reason = message((choice or {}).get("reason") or "")
        if reason != self.cpu_decision.toolTip():
            self.cpu_decision.setToolTip(reason)
        note = reason or self._cpu_hint
        if note != self.cpu_note.text():
            self.cpu_note.setText(note)

    def update_estimate(self) -> None:
        item = self.item
        estimate = (item.plan or {}).get("estimate") or {}
        req, progress = item.request, item.progress or {}
        mode = req.get("video_rate_mode")
        done, running = item.status == "done", item.status == "running"
        pipeline = progress.get("gpu_pipeline") if done or running else None
        choice = progress.get("cpu_choice") if (done or running) and req.get("video_cpu_auto") else None
        self._show_decision(choice, pipeline)
        self._show_resume(progress.get("resume") or {})
        size, saving = estimate.get("output_bytes"), estimate.get("savings_percent")
        source = ((item.media or {}).get("stamp") or {}).get("size")
        seconds = estimate.get("seconds")
        if done:
            size = progress.get("output_bytes")
            saving = (1 - size / source) * 100 if size and source else None
            seconds = progress.get("elapsed_seconds")
        elif running:
            if revised := progress.get("estimated_output_bytes"):
                size = revised
                saving = (1 - size / source) * 100 if source else None
            duration = (item.media or {}).get("duration")
            try:
                speed = float((progress.get("speed") or "").strip().removesuffix("x"))
            except ValueError:
                speed = 0
            if duration and math.isfinite(speed) and speed > 0 and progress.get("seconds") is not None:
                seconds = max(0, duration - progress["seconds"]) / speed
            elif seconds is not None:
                seconds *= 1 - max(0, min(1, progress.get("fraction") or 0))
        rate = estimate.get("video_kbps")
        if saving is not None and saving < 0:
            savings_label = tr("实际增大") if done else tr("预计增大")
        else:
            savings_label = tr("实际压缩率") if done else tr("预计压缩率")
        time_label = tr("预计剩余") if running else tr("实际用时") if done else tr("预计用时")
        stats = {
            "Size": (tr("实际体积") if done else tr("预计体积"), size_label(size) or "—"),
            "Savings": (savings_label, f"{abs(saving):.1f}%" if saving is not None else "—"),
            "Time": (time_label, _time_label(seconds)),
            "Bitrate": (tr("预估视频码率") if mode == "quality" else tr("计划视频码率"), f"{rate:,} kbps" if rate else "—"),
        }
        for name, (title, text) in stats.items():
            header, value = self.metrics[name]
            header.setText(title)
            value.setText(text)
        if done and size and source and size > source and mode == "smart":
            note = tr("输出体积超过原文件，已保留最小的完整结果。")
        elif running and progress.get("message") and progress["message"] != (pipeline or {}).get("reason"):
            note = message(progress["message"])
        elif mode == "smart":
            if saving is not None and saving < 0:
                note = tr("音轨和封装开销较大，预计可能超过原文件大小。可减少音轨或降低音频码率。")
            elif size:
                note = tr("默认尽量保留画质，避免文件变大。预计体积和用时仅供参考。")
            else:
                note = tr("源文件信息不足，无法准确估算体积。默认尽量保留画质。")
        elif mode == "size":
            note = tr("目标包含音频和封装，过小会降低画质。超限会自动重试，仍超限则不写出。")
        elif mode == "quality":
            note = tr("恒定质量下体积随画面复杂度变化，预估误差较大，文件可能增大。")
        else:
            note = tr("体积包含音频和封装，实际码率和耗时受画面内容与硬件负载影响。")
        self.note.setText(note)

    def _show_resume(self, resume: dict) -> None:
        item = self.item
        text = message(resume.get("summary") or "")
        if item.ready:
            req = item.request
            duration = (item.media or {}).get("duration") or 0
            selected = set(item.indices)
            videos = [s for s in item.streams if s["index"] in selected and s["kind"] == "video"
                      and not s.get("attached_pic")]
            if item.restored_plan_id and item.restored_plan_id != item.plan["plan_id"]:
                text = tr("源文件或转换方案已变化，请核对新预览。旧分段可能无法复用。")
            elif len(videos) == 1 and not req.get("video_fps") and (
                    req.get("video_segments") or req.get("video_cpu_auto") or duration >= 60):
                text = (tr("断点续转 · 开始时会核验已有分段，仅复用与当前方案匹配的进度。") if item.restored_plan_id
                        else tr("支持分段时自动保存进度。保持原设置和输出位置，再次转换即可续转。"))
            elif item.restored_plan_id:
                text = tr("已恢复任务设置。整片转换需从头开始。")
        elif item.status in ("error", "cancelled") and resume.get("saved"):
            text = tr("{summary}。保持原设置和输出位置，再次转换即可续转。", summary=text)
        if self.resume_detail.text() != text:
            self.resume_detail.setText(text)
        if self.resume_detail.isHidden() == bool(text):
            self.resume_detail.setVisible(bool(text))

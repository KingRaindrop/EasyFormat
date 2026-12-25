"""Time identical real Qt workloads in fresh, alternating processes.

Run python -B -m tests.bench_queue [--baseline PATH_TO_TRUSTED_CHECKOUT] --warmup --rounds 6.
The baseline need not contain this script. All app settings, media and outputs
live in temporary directories. Use --report to keep raw measured pairs as JSON.
For each pair, negative current-minus-baseline times mean the current run was
faster. The image total excludes changing pages and configuring the first item.

CPU and Windows logical I/O count only the Qt process during the two workflows
(including preview and UI interactions), excluding FFmpeg children and output
verification. Process I/O includes cached and non-disk traffic. The Windows peak
working set covers process startup through the end of the video workflow.
Queue metrics count successful snapshot replacements, append writes and mmap
assignments separately. Mapped bytes changed are not physical write traffic.
Separate edit_* metrics cover 20 one-at-a-time edits of a fresh 1,000-item queue.
"""
from __future__ import annotations

import argparse
from collections import Counter
import ctypes as ct
from hashlib import sha256
import json
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter, process_time


ROOT = Path(__file__).resolve().parents[1]
COUNT = 1000
EDITS = 20
IMAGE_STAGES = ("import", "preview", "apply", "images")


class _IOCounters(ct.Structure):
    _fields_ = [(name, ct.c_uint64) for name in (
        "read_ops", "write_ops", "other_ops", "read_bytes", "write_bytes", "other_bytes")]


class _MemoryCounters(ct.Structure):
    _fields_ = [("size", ct.c_uint32), ("faults", ct.c_uint32),
                ("peak", ct.c_size_t), ("remaining", ct.c_size_t * 7)]


def process_metrics() -> dict:
    values = {"cpu_ms": process_time() * 1000}
    if os.name == "nt":
        kernel = ct.WinDLL("kernel32", winmode=0x800, use_last_error=True)
        kernel.GetCurrentProcess.restype = ct.c_void_p
        process = ct.c_void_p(kernel.GetCurrentProcess())
        io = _IOCounters()
        memory = _MemoryCounters(ct.sizeof(_MemoryCounters))
        if not kernel.GetProcessIoCounters(process, ct.byref(io)):
            raise ct.WinError(ct.get_last_error())
        if not kernel.K32GetProcessMemoryInfo(process, ct.byref(memory), memory.size):
            raise ct.WinError(ct.get_last_error())
        values.update(read_ops=io.read_ops, write_ops=io.write_ops, read_bytes=io.read_bytes,
                      write_bytes=io.write_bytes, peak_working_set_bytes=memory.peak)
    return values


def count_queue_writes(queue) -> Counter:
    """Instrument only the isolated worker's queue files, at the application boundary."""
    writes = Counter(queue_replace_ops=0, queue_replace_bytes=0, queue_append_ops=0, queue_append_bytes=0,
                     queue_mmap_init_ops=0, queue_mmap_init_bytes=0, queue_mmap_ops=0, queue_mmap_bytes=0)
    if queue is None:
        return writes  # Older checkouts without a persistent queue.
    from desktop_ui import session

    replace = session._replace

    def counted_replace(path, data):
        replace(path, data)
        writes["queue_replace_ops"] += 1
        writes["queue_replace_bytes"] += len(data)

    class AppendStream:
        def __init__(self, stream):
            self.stream = stream

        def __getattr__(self, name):
            return getattr(self.stream, name)

        def __enter__(self):
            self.stream.__enter__()
            return self

        def __exit__(self, *args):
            return self.stream.__exit__(*args)

        def write(self, data):
            size = self.stream.write(data)
            writes["queue_append_ops"] += 1
            writes["queue_append_bytes"] += size
            return size

    class QueuePath(type(Path())):
        def open(self, mode="r", *args, **kwargs):
            stream = super().open(mode, *args, **kwargs)
            return AppendStream(stream) if "a" in mode else stream

    session._replace = counted_replace
    queue.path, queue.results = QueuePath(queue.path), QueuePath(queue.results)
    if hasattr(session, "mmap"):
        class QueueMap(session.mmap):
            def __setitem__(self, key, value):
                super().__setitem__(key, value)
                if isinstance(key, slice):
                    writes["queue_mmap_init_ops"] += 1
                    writes["queue_mmap_init_bytes"] += len(value)
                else:
                    writes["queue_mmap_ops"] += 1
                    writes["queue_mmap_bytes"] += 1

        session.mmap = QueueMap
    return writes


def collect(totals: Counter, before: dict, writes: Counter) -> None:
    after = process_metrics() | dict(writes)
    for key, value in after.items():
        if key == "peak_working_set_bytes":
            totals[key] = value
        else:
            totals[key] += value - before[key]


def timings(samples: dict[str, float]) -> dict[str, float]:
    # Compute the total from the reported stage times so logs are reproducible.
    row = {k: round(v, 2) for k, v in samples.items()}
    row["image_stages"] = round(sum(row[k] for k in IMAGE_STAGES), 2)
    return row


def paired_deltas(baseline: list[dict], current: list[dict]) -> list[dict]:
    return [{k: round(new[k] - old[k], 2) for k in old}
            for old, new in zip(baseline, current, strict=True)]


def inputs(work: Path, ffmpeg: Path) -> None:
    from PIL import Image

    src = work / "source"
    src.mkdir()
    first = src / "照片-0000.png"
    Image.new("RGB", (16, 12), (1, 123, 45)).save(first)
    png = first.read_bytes()
    for i in range(1, COUNT):
        (src / f"照片-{i:04}.png").write_bytes(png)
    subprocess.run([ffmpeg, "-v", "error", "-nostdin", "-n", "-f", "lavfi", "-i",
                    "testsrc2=size=1920x1080:rate=30:duration=6", "-f", "lavfi", "-i",
                    "sine=frequency=500:sample_rate=48000:duration=6", "-c:v", "libx264",
                    "-preset", "ultrafast", "-crf", "18", "-c:a", "aac", src / "1080p.mp4"],
                   check=True, timeout=60)


def measure(source: Path, work: Path, tools: Path, version: str) -> dict:
    # This worker starts with -I. The imported workbench must come from the
    # requested checkout, not the checkout containing the benchmark itself.
    sys.path.insert(0, str(source))
    from PIL import Image
    from PySide6.QtCore import QSettings, QTimer, Qt
    from PySide6.QtWidgets import QApplication, QPushButton
    from desktop_ui import window
    from desktop_ui.controller import request_for
    from format_core import workbench
    from tests.ui_bulk_smoke import wait_until

    for module in (window, workbench):
        assert Path(module.__file__).resolve().parent.parent == source
    app = QApplication([])
    with TemporaryDirectory(dir=work) as temp:
        scratch = Path(temp)
        output = scratch / "outputs"
        output.mkdir()
        prefs = QSettings(str(scratch / "prefs.ini"), QSettings.Format.IniFormat)
        prefs.setValue("appearance/language", "zh_CN")
        prefs.setValue("appearance/theme", "light")
        prefs.setValue("appearance/switchMotion", False)
        journal = scratch / "queue-v1.json"

        def convert(before):
            assert w.start.isEnabled()
            started = perf_counter()
            w.start.click()
            assert c.active
            wait_until(lambda: not c.active)
            finished = perf_counter()
            collect(totals, before, writes)
            assert all(i.status == "done" for i in c.items.values()), c.selected.error
            if queue is not None:
                saved = type(queue)(scratch).load()
                assert saved and len(saved.rows) == len(c.items)
                assert {row.id for row in saved.rows if row.state == "done"} == set(c.items)
            return (finished - started) * 1000, finished

        w = window.WorkbenchWindow(settings=prefs, tools_dir=str(tools))
        w.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        w.resize(1024, 680)
        w.show()
        c = w.controller
        try:
            queue = getattr(c, "session", None)
            assert queue is not None or version == "baseline", "queue persistence was not active"
            writes = count_queue_writes(queue)
            totals = Counter()
            wait_until(lambda: c.tools is not None)
            assert c.tools["ok"], c.tools
            c.set_output(str(output))
            paths = sorted(str(p) for p in (work / "source").glob("*.png"))
            assert len(paths) == COUNT
            app.processEvents()
            ticks = []
            timer = QTimer(w, interval=20)
            timer.timeout.connect(lambda: ticks.append(perf_counter()))
            before = process_metrics() | dict(writes)
            timer.start()
            start = perf_counter()
            c.offer_paths(paths)
            imported = perf_counter()
            wait_until(lambda: not c.analyzing)
            previewed = perf_counter()
            assert len(c.ready) == COUNT and len(w._cards) == 20
            w.page.setCurrentIndex(49)
            c.toggle_priority(c.selected.id)
            w.findChild(QPushButton, "target-bmp").click()
            wait_until(lambda: c.selected.ready)
            before_apply = perf_counter()
            c.apply_to_similar(c.selected, lambda targets: len(targets) == COUNT - 1)
            wait_until(lambda: not c.analyzing)
            applied = perf_counter()
            assert len(c.ready) == COUNT and all(i.request["target"] == "bmp" for i in c.ready)
            assert c.start_items[0] is c.selected
            images, converted = convert(before)
            timer.stop()
            if "peak_working_set_bytes" in totals:
                totals["image_peak_working_set_bytes"] = totals["peak_working_set_bytes"]
            assert len(ticks) > 1
            gap = max(b - a for a, b in zip([start, *ticks], [*ticks, converted]))
            files = list(output.glob("*.bmp"))
            assert len(files) == COUNT
            image_hashes = {sha256(p.read_bytes()).hexdigest() for p in files}
            assert len(image_hashes) == 1
            with Image.open(files[0]) as bmp:
                assert bmp.size == (16, 12) and bmp.getpixel((0, 0)) == (1, 123, 45)
            w.clear.click()
            assert not c.items

            before = process_metrics() | dict(writes)
            if "peak_working_set_bytes" in before:
                totals["after_checks_peak_working_set_bytes"] = before["peak_working_set_bytes"]
            c.offer_paths([str(work / "source" / "1080p.mp4")])
            wait_until(lambda: not c.analyzing)
            req = dict(request_for("transcode", "mp4"), video_codec="h264", video_threads=4,
                       video_acceleration="cpu", video_rate_mode="quality", video_quality=23,
                       video_preset="balanced")
            c.change(c.selected, req)
            wait_until(lambda: not c.analyzing)
            assert c.selected.ready, c.selected.error
            track = c.selected.plan["outputs"][0]["tracks"][0]
            assert (track["encoder"], track["video_threads"]) == ("libx264", 4)
            video, _ = convert(before)
            result, = output.glob("*.mp4")
            probe = tools / ("ffprobe.exe" if os.name == "nt" else "ffprobe")
            info = subprocess.check_output([probe, "-v", "error", "-count_frames", "-show_entries",
                                            "stream=codec_name,nb_read_frames", "-of", "json", result], timeout=60)
            stream, audio = json.loads(info)["streams"]
            assert (stream["codec_name"], int(stream["nb_read_frames"]), audio["codec_name"]) == ("h264", 180, "aac")

            # Isolate repeated small queue edits from both conversion measurements.
            w.clear.click()
            assert not c.items
            c.offer_paths(paths)
            wait_until(lambda: not c.analyzing)
            assert len(c.ready) == COUNT
            priority_ids = list(c.items)[:EDITS]
            edits = Counter()
            before = process_metrics() | dict(writes)
            started = perf_counter()
            for item_id in priority_ids:
                c.toggle_priority(item_id)
            elapsed = (perf_counter() - started) * 1000
            collect(edits, before, writes)
            edits.pop("peak_working_set_bytes", None)  # Process peak cannot be reset per stage.
            if queue is not None:
                saved = type(queue)(scratch).load()
                assert saved and len(saved.rows) == COUNT
                assert [row.id for row in saved.rows if row.priority] == priority_ids
                assert totals["queue_replace_ops"] and not c._session_warned
            return {"import": (imported - start) * 1000, "preview": (previewed - imported) * 1000,
                    "apply": (applied - before_apply) * 1000, "images": images, "video": video,
                    "max_ui_gap": gap * 1000, **totals,
                    "edit_ms": elapsed, **{f"edit_{key}": value for key, value in edits.items()},
                    "bmp_sha256": image_hashes.pop(), "video_sha256": sha256(result.read_bytes()).hexdigest()}
        finally:
            w.hide()
            c.shutdown()
            app.processEvents()
            assert not journal.exists() and not journal.with_suffix(".results").exists()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--warmup", action="store_true", help="discard the first pair")
    parser.add_argument("--current-first", action="store_true", help="reverse the alternating order")
    parser.add_argument("--scratch", type=Path)
    parser.add_argument("--report", type=Path, help="write a new JSON file with raw measured pairs")
    parser.add_argument("--worker", nargs=4, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        source, work, tools, version = args.worker
        print(json.dumps(measure(Path(source), Path(work), Path(tools), version)))
        return
    if args.rounds < 1:
        parser.error("--rounds must be positive")
    if args.report and args.report.exists():
        parser.error("--report must name a new file")
    from format_core import discover_tools

    tools = discover_tools()
    paths = {"baseline": args.baseline.resolve(strict=True)} if args.baseline else {}
    paths["current"] = ROOT
    values = {label: [] for label in paths}
    pairs = []
    with TemporaryDirectory(dir=args.scratch) as temp:
        work = Path(temp).resolve()
        inputs(work, Path(tools.ffmpeg))
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen", CUDA_CACHE_PATH=str(work / "cuda"))
        hashes = None
        for i in range(-int(args.warmup), args.rounds):
            order = list(reversed(paths) if (i + args.current_first) % 2 else paths)
            pair = {"pair": i + 1, "order": order}
            for label in order:
                command = [sys.executable, "-I", "-B", __file__, "--worker", paths[label],
                           work, Path(tools.ffmpeg).parent, label]
                row = json.loads(subprocess.check_output(command, cwd=work, env=env, timeout=360))
                digests = (row.pop("bmp_sha256"), row.pop("video_sha256"))
                if hashes is None:
                    hashes = digests
                    print("BMP and MP4 SHA-256", *hashes)
                assert digests == hashes, "different output content"
                row = timings(row)
                print(label, i + 1 if i >= 0 else "warmup", row, flush=True)
                if i >= 0:
                    values[label].append(row)
                    pair[label] = row
            if i >= 0:
                pairs.append(pair)
        if args.report:
            report = {"warmup_pairs": int(args.warmup), "image_count": COUNT, "priority_edits": EDITS,
                      "units": "ms unless the key ends in _bytes or _ops",
                      "scope": {
                          "image_stages": "import + preview + apply + images, excluding intervening UI actions",
                          "max_ui_gap": "Longest interval between Qt timer callbacks (20 ms target) during image work",
                          "video": "6 s, 1080p30, libx264, 4 threads, CRF 23, balanced, AAC",
                          "process": "Qt CPU and logical I/O over image and video workflows including UI actions; "
                                     "excludes child processes and validation. Not physical disk traffic.",
                          "peak_working_set_bytes": "Qt process peak from startup to the end of video conversion. "
                                                    "image_* and after_checks_* use earlier cutoffs immediately "
                                                    "before and after image verification.",
                          "queue": "Successful atomic replacements, append writes, mmap initialization slices "
                                   "and individual mapped status updates, counted separately",
                          "edit": "Toggle priority one item at a time in a fresh queue, outside both workflows",
                      },
                      "bmp_sha256": hashes[0], "video_sha256": hashes[1], "pairs": pairs}
            with args.report.open("x", encoding="utf-8") as stream:
                json.dump(report, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
        if args.baseline:
            values["paired delta (current - baseline)"] = paired_deltas(values["baseline"], values["current"])
        for label, rows in values.items():
            print(label, "median [min, max] in ms, bytes or ops as indicated")
            for metric in rows[0]:
                samples = [row[metric] for row in rows]
                print(f"  {metric}: {median(samples):.3f} [{min(samples):.2f}, {max(samples):.2f}]")


if __name__ == "__main__":
    main()

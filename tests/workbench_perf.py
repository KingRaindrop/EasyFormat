"""Time real preview and image jobs. Run python -B -m tests.workbench_perf."""
from __future__ import annotations

import hashlib
import shutil
import subprocess
import tempfile
from pathlib import Path
from statistics import median
from time import perf_counter, sleep

from PySide6.QtCore import QCoreApplication

from desktop_ui.controller import WorkbenchController
from format_core import discover_tools
from format_core.workbench import PlanPayload, StartJobPayload


def preview(controller, paths):
    for key in list(controller.items):
        controller.remove(key)
    start = perf_counter()
    controller.offer_paths(paths)
    while any(item.status == "probing" for item in controller.items.values()):
        QCoreApplication.processEvents()
        if perf_counter() - start > 30:
            raise TimeoutError("preview did not finish")
        sleep(0.0005)
    elapsed = perf_counter() - start
    assert [item.path for item in controller.ready] == paths, [i.error for i in controller.items.values()]
    return elapsed


def image_job(service, payload):
    start = perf_counter()
    job_id = service.start_job(payload)["job_id"]
    assert service.find_job(job_id).finished.wait(30)
    elapsed = perf_counter() - start
    events, _ = service.snapshot_job(job_id)
    result, = [e for _, e in events if e["type"] == "result"]
    assert result["ok"], result
    out, = result["published"]
    return elapsed, hashlib.sha256(Path(out).read_bytes()).hexdigest()


def main():
    app = QCoreApplication.instance() or QCoreApplication([])
    tools = discover_tools()
    controller = WorkbenchController(tools_dir=str(Path(tools.ffmpeg).parent))
    try:
        controller.tools = controller.service.get_tools()
        assert controller.tools["ok"]
        with tempfile.TemporaryDirectory(prefix="easyformat-perf-") as folder:
            root = Path(folder).resolve()
            src = root / "sample.mp4"
            img = root / "test.png"
            ff = [tools.ffmpeg, "-v", "error", "-nostdin", "-f", "lavfi", "-i"]
            subprocess.run([*ff, "testsrc2=size=640x480:rate=25:duration=0.6", "-f", "lavfi",
                            "-i", "sine=duration=0.6", "-c:v", "libx264", "-c:a", "aac", src], check=True)
            subprocess.run([*ff, "testsrc2=size=3840x2160,format=rgba", "-frames:v", "1", img], check=True)
            spec = PlanPayload(path=str(img), request={"mode": "transcode", "target": "bmp"})
            token = controller.service.build_plan(spec)["plan"]["plan_id"]
            job = StartJobPayload(items=[dict(item_id="image", **spec.model_dump(), expect_plan=token)])
            batches = [[str(shutil.copyfile(src, root / f"{r}-{i}.mp4")) for i in range(16)] for r in range(6)]
            previews = [preview(controller, batch) for batch in batches]
            images, hashes = zip(*(image_job(controller.service, job) for _ in range(6)))
            assert len(set(hashes)) == 1
            print("16 MP4 preview median (ms)", round(median(previews[1:]) * 1000, 2))
            print("4K RGBA PNG to BMP job median (ms)", round(median(images[1:]) * 1000, 2), hashes[0])
    finally:
        controller.shutdown()
        app.processEvents()


if __name__ == "__main__":
    main()

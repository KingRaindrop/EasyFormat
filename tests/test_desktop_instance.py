"""Exercise desktop launch election and the real Qt IPC in independent processes."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import ExitStack
from importlib.util import find_spec
from pathlib import Path


_ROOT = Path(__file__).resolve().parents[1]
_LAUNCH = """
import json
import sys
from pathlib import Path
from PySide6.QtCore import QCoreApplication, QTimer
from format_core.desktop_instance import DesktopInstance

app = QCoreApplication(sys.argv[:1])
state, election, receipts, stop = map(Path, sys.argv[1:5])
path = sys.argv[5] if len(sys.argv) == 6 else None
instance = DesktopInstance(state)

def record(value):
    with receipts.open('a', encoding='utf-8') as file:
        file.write(json.dumps(value) + '\\n')

instance.requested.connect(lambda path: record({'forwarded': path}))
try:
    primary = instance.acquire_or_forward(path, timeout=15)
    election.write_text('primary' if primary else 'secondary', encoding='ascii')
    if primary:
        record({'initial': path})
        timer = QTimer()
        timer.timeout.connect(lambda: app.exit(0) if stop.exists() else None)
        timer.start(25)
        QTimer.singleShot(25000, lambda: app.exit(2))
        sys.exit(app.exec())
finally:
    instance.close()
"""


@unittest.skipUnless(sys.platform == 'win32' and find_spec('PySide6') is not None, 'requires Qt on Windows')
class DesktopInstanceTests(unittest.TestCase):
    def test_simultaneous_launches_forward_to_one_owner_and_allow_restart(self) -> None:
        with tempfile.TemporaryDirectory(prefix='easyformat-ipc-') as temp, ExitStack() as stack:
            root = Path(temp)
            state = root / 'ipc'
            stop = root / 'stop'

            def launch(name: str, path: str | None, *, windowed: bool = False):
                election = root / f'{name}.role'
                receipts = root / f'{name}.log'
                executable = Path(sys.executable)
                sibling = executable.with_name('pythonw.exe')
                if windowed and sibling.is_file():
                    executable = sibling  # The Explorer verb uses the windowed launcher when available.
                cmd = [str(executable), '-B', '-c', _LAUNCH, str(state), str(election), str(receipts), str(stop)]
                if path is not None:
                    cmd.append(path)
                stderr = stack.enter_context((root / f'{name}.err').open('w+', encoding='utf-8', errors='replace'))
                proc = subprocess.Popen(cmd, cwd=_ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=stderr)

                def cleanup() -> None:
                    if proc.poll() is None:
                        proc.kill()
                    proc.wait(timeout=5)

                stack.callback(cleanup)
                return proc, election, receipts, stderr

            def check_exit(launch_info) -> None:
                proc, _, _, stderr = launch_info
                code = proc.wait(timeout=20)
                stderr.seek(0)
                self.assertEqual(code, 0, stderr.read())

            def wait_for_roles(launches) -> list[str]:
                deadline = time.monotonic() + 20
                while time.monotonic() < deadline:
                    roles = [election.read_text(encoding='ascii') if election.exists() else '' for _, election, _, _ in launches]
                    if all(roles):
                        return roles
                    for info, role in zip(launches, roles):
                        if not role and info[0].poll() is not None:
                            check_exit(info)
                            self.fail('launcher exited without recording its role')
                    time.sleep(.025)
                self.fail('launcher did not report its role')

            paths = [str(root / name) for name in ('中文 音轨.flac', '封面 & 预览.png', '第一批 文档.pdf')]
            launches = [launch(str(i), path) for i, path in enumerate(paths)]
            roles = wait_for_roles(launches)
            self.assertCountEqual(roles, ['primary', 'secondary', 'secondary'])
            owner = roles.index('primary')
            for info, role in zip(launches, roles):
                if role == 'secondary':
                    check_exit(info)

            explorer_path = str(root / '右键打开 空格 & Unicode.flac')
            for name, path in [('explorer', explorer_path), ('activate', None)]:
                forwarded_launch = launch(name, path, windowed=True)
                check_exit(forwarded_launch)
                self.assertEqual(forwarded_launch[1].read_text(encoding='ascii'), 'secondary')

            stop.touch()
            check_exit(launches[owner])
            initial, *forwarded = [json.loads(line) for line in launches[owner][2].read_text(encoding='utf-8').splitlines()]
            self.assertEqual(initial, {'initial': paths[owner]})
            expected_paths = [p for i, p in enumerate(paths) if i != owner] + [explorer_path, None]
            self.assertCountEqual(forwarded, [{'forwarded': p} for p in expected_paths])

            restart = launch('restart', None)
            check_exit(restart)
            self.assertEqual(restart[1].read_text(encoding='ascii'), 'primary')

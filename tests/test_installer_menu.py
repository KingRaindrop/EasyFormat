"""Check the native wizard and Explorer menu contracts without opening HKCU."""
from pathlib import Path, PureWindowsPath
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest

from format_core import explorer_menu
from format_core.workbench import INPUT_EXTENSIONS


ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "scripts/installer"
ISS = (INSTALLER / "explorer.iss").read_text(encoding="utf-8-sig")
MESSAGES = (INSTALLER / "messages.iss").read_text(encoding="utf-8-sig")
SETUP = (INSTALLER / "EasyFormat.iss").read_text(encoding="utf-8-sig")


def constant(name: str) -> str:
    """Join the comma-separated extension table's Pascal string literals."""
    declaration = re.search(rf"\b{name}\s*=\s*([^;]+);", ISS, re.DOTALL)
    return "".join(re.findall(r"'([^']*)'", declaration.group(1)))


class InstallerMenuContract(unittest.TestCase):
    def test_supported_extensions_and_verb_match_desktop(self):
        self.assertEqual(constant("ExplorerExtensions").split(","), sorted(INPUT_EXTENSIONS))
        self.assertEqual(constant("ExplorerVerb"), explorer_menu._VERB)
        self.assertEqual(constant("ExplorerOwner"), explorer_menu._OWNER)
        labels = dict(re.findall(r"^(\w+)\.ExplorerLabel=(.+)$", MESSAGES, re.MULTILINE))
        catalog = json.loads((ROOT / "desktop_ui/locales/en/desktop.json").read_text(encoding="utf-8"))
        self.assertEqual(labels, {"zhcn": explorer_menu._LABEL, "en": catalog[explorer_menu._LABEL]})
        self.assertIn("'MUIVerb', CustomMessage('ExplorerLabel')", ISS)

    def test_installer_languages_and_action_captions(self):
        self.assertIn("LanguageDetectionMethod=uilanguage", SETUP)
        self.assertIn("ShowLanguageDialog=no", SETUP)
        self.assertIn("UsePreviousLanguage=no", SETUP)
        cleanup = (INSTALLER / "cleanup.iss").read_text(encoding="utf-8-sig")
        self.assertIn(r"RegDeleteValue(HKCU, Prefs + '\appearance', 'language')", cleanup)
        self.assertIn("  CleanDesktopData;", SETUP)
        languages = re.findall(r'^Name: "(\w+)"; MessagesFile:', SETUP, re.MULTILINE)
        self.assertEqual(languages, ["en", "zhcn"])
        messages = {}
        for lang in languages:
            pairs = re.findall(rf"^{lang}\.(\w+)=(.+)$", MESSAGES, re.MULTILINE)
            messages[lang] = {key: sorted(re.findall(r"%[1-9n]", value)) for key, value in pairs}
            self.assertEqual(len(messages[lang]), len(pairs))
            for action in ("Install", "Update", "Repair"):
                self.assertIn("Action" + action, messages[lang])
        self.assertEqual(messages["en"], messages["zhcn"])

    def test_install_repair_and_update_use_the_native_button(self):
        wizard = (INSTALLER / "wizard.iss").read_text(encoding="utf-8-sig")
        artwork = (INSTALLER / "art.py").read_text(encoding="utf-8-sig")
        self.assertEqual(set(re.findall(r"ActionName := '(\w+)';", wizard)), {"Install", "Repair", "Update"})
        self.assertIn("NextButton.Caption := CustomMessage('Action' + ActionName);", wizard)
        self.assertNotIn("TBitmapButton", wizard)
        self.assertNotRegex(SETUP, r"-(Install|Repair|Update)\.png")
        self.assertNotIn("messages.iss", artwork)

    def test_optional_tool_pair_uses_the_visible_checkbox(self):
        files = [line for line in SETUP.splitlines() if line.startswith(r'Source: "{#Payload}\engines')]
        self.assertEqual(len(files), 4)
        self.assertTrue(all("Check: BundledToolsSelected" in line for line in files))
        for name, digest in (("ffmpeg", "FfmpegDigest"), ("ffprobe", "FfprobeDigest")):
            rule, = (line for line in files if "\\" + name + '.exe"' in line)
            self.assertIn("and EngineNeedsInstall('" + name + ".exe', '{#" + digest + "}')", rule)
        check = (INSTALLER / "tools.iss").read_text(encoding="utf-8").split("function EngineNeedsInstall", 1)[1]
        self.assertIn("if not IsUpgrade then Exit;", check)
        self.assertIn("not LocalPlainPath(Path)", check)
        self.assertIn("CompareText(GetSHA256OfFile(Path), Digest) <> 0", check)
        self.assertIn("UninstallLogMode=append", SETUP)
        self.assertIn("else Result := ToolsChoice.Checked;", SETUP)
        self.assertIn("Result := WizardIsTaskSelected('ffmpeg')", SETUP)
        self.assertIn("if IsUpgrade and not BundledToolsSelected then RetireBundledTools;", SETUP)

    def test_external_setup_has_no_engine_task_files_or_retirement(self):
        def compile_external(source):
            # Only expand this feature flag. Keep the other conditional
            # branches to inspect both test and production code.
            source = re.sub(r"(?ms)^#ifdef ExternalToolsOnly\n(.*?)^#else\n.*?^#endif$", r"\1", source)
            return re.sub(r"(?ms)^#ifndef ExternalToolsOnly\n.*?^#endif$", "", source)

        setup = compile_external(SETUP)
        wizard = compile_external((INSTALLER / "wizard.iss").read_text(encoding="utf-8"))
        tools = compile_external((INSTALLER / "tools.iss").read_text(encoding="utf-8"))
        for entry in ('Name: "ffmpeg"', r"{#Payload}\engines", "RetireBundledTools", "BundledToolsSelected",
                      "ToolsChoice", "TaskFlag('ffmpeg'", "RetireTool(", "EngineNeedsInstall"):
            self.assertNotIn(entry, setup + wizard + tools)
        self.assertIn("LocalPlainPath", tools)
        for key in ("ExternalTools", "ExternalHint"):
            self.assertIn(f"CustomMessage('{key}')", wizard)
            for lang in ("en", "zhcn"):
                self.assertIn(f"{lang}.{key}=", MESSAGES)
        self.assertIn("DesktopChoice := Choice", wizard)
        self.assertIn("WizardSelectTasks(Selections)", wizard)

    def test_release_includes_queue_localization(self):
        scripts = ROOT / "scripts"
        release = (scripts / "build-installer.ps1").read_text(encoding="utf-8-sig")
        self.assertIn("$current = Get-EasyFormatVersion $root", release)
        self.assertIn("if (!$TestBuild -and $Version -cne $current)", release)
        self.assertIn('"/DBuildVersion=$Version"', release)
        self.assertIn("AppVersion={#BuildVersion}", SETUP)
        self.assertNotIn("#define BuildVersion", SETUP)
        self.assertIn("SignedUninstaller=yes", SETUP)
        self.assertIn("Assert-EasyFormatSignature $output $signing", release)
        spec = (scripts / "EasyFormat.spec").read_text(encoding="utf-8")
        self.assertIn("desktop_ui/release.json", spec)
        self.assertIn("version=win_version", spec)
        for filename in ("build-installer.ps1", "build-native.ps1", "pack-native.py", "test-native-formats.py"):
            script = (scripts / filename).read_text(encoding="utf-8-sig").replace("\\", "/")
            self.assertIn("_internal/desktop_ui/locales/en/session.json" if filename != "test-native-formats.py"
                          else "desktop_ui/locales/en/session.json", script)

    @unittest.skipUnless(shutil.which("pwsh"), "requires PowerShell 7")
    def test_release_version_signing_and_vm_guards(self):
        # Exercise the default refusal paths before accessing any store or installer.
        command = r"""
$ErrorActionPreference = 'Stop'
. ./scripts/windows-release.ps1
$current = (Get-Content -LiteralPath desktop_ui/release.json -Raw | ConvertFrom-Json).version
if ((Get-EasyFormatVersion $PWD.Path) -ne $current) { throw 'Release version mismatch' }
if (Get-EasyFormatSigner '' '') { throw 'Signing should be disabled by default' }
function Assert-Guard([scriptblock]$Action, [string]$Expected) {
    try { & $Action } catch {
        if ($_.Exception.Message -notlike $Expected) { throw }
        return
    }
    throw 'Release preflight did not reject an invalid request'
}
Assert-Guard { Get-EasyFormatSigner 'invalid' '' } '*RFC 3161*'
Assert-Guard { Get-EasyFormatSigner ('0'*40) 'https://example.invalid/ $f' } '*RFC 3161*'
Assert-Guard {
    ./scripts/test-release-vm.ps1 -PreviousSetup missing.exe -Setup missing.exe -SetupSha256 ('1'*64)
} '*DisposableWindowsVm*'
if ($IsWindows) {
    Assert-Guard { ./scripts/build-installer.ps1 -Version 0.0.0 } '*desktop_ui/release.json*'
    Assert-Guard {
        ./scripts/test-installer.ps1 -Setup missing.exe -ExternalToolsOnly -SwitchToolsOnUpgrade
    } '*ExternalToolsOnly*'
    Assert-Guard {
        ./scripts/test-installer.ps1 -Setup missing.exe -UpgradeSetup missing.exe -CheckMigration
    } '*Migration requires*'
}
"""
        result = subprocess.run([shutil.which("pwsh"), "-NoProfile", "-NonInteractive", "-Command", command],
                                cwd=ROOT, capture_output=True, timeout=25)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_uninstall_removes_only_known_queue_files_in_each_desktop_root(self):
        script = (INSTALLER / "cleanup.iss").read_text(encoding="utf-8-sig")
        self.assertIn(r"CleanDesktopRoot(ExpandConstant('{app}\uninstall-test-data'))", script)
        self.assertIn(r"CleanDesktopRoot(ExpandConstant('{localappdata}\EasyFormat'))", script)
        self.assertIn(r"CleanDesktopRoot(AddBackslash(Profile) + 'AppData\LocalLow\EasyFormat')", script)
        root = script.split("procedure CleanDesktopRoot(", 1)[1].split("procedure CleanDesktopData", 1)[0]
        self.assertIn("if not LocalPlainPath(Root) then Exit;", root)
        self.assertIn("if not LocalPlainPath(Path) then Exit;", script)
        self.assertEqual(re.findall(r"DeleteDesktopFile\(Root \+ '\\(queue[^']+)'\);", root),
                         ["queue-v1.json", "queue-v1.results"])
        self.assertNotIn("DelTree(", script)

    @unittest.skipUnless(shutil.which("pwsh"), "requires PowerShell 7")
    def test_package_preflight_preserves_existing_state(self):
        script = (ROOT / "scripts/test-native-package.ps1").read_text(encoding="utf-8-sig")
        before_launch = script.split("function Start-Workbench", 1)[1].split("Start-Process", 1)[0]
        self.assertIn("Assert-RecoveryState -BeforeLaunch -Pending:$Empty", before_launch)
        self.assertIn("LocalLow/EasyFormat", script)
        # Exercise only the read-only preflight against two private test roots.
        # Never launch the desktop EXE or inspect the current user's AppData.
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Path(tmp)
            roots = [fixture / name / "EasyFormat" for name in ("Local", "LocalLow")]
            for root in roots:
                (root / "diagnostics").mkdir(parents=True)
            sample = str(fixture / "sample.mp4")
            records = [{"path": sample, "request": {
                "mode": "transcode", "target": "mp4", "video_acceleration": "cpu", "video_codec": "hevc"}}]
            ini = "[recovery]\npendingVideosV1=" + json.dumps(json.dumps(records)) + "\n"
            (roots[0] / "recovery.ini").write_text(ini, encoding="utf-8")
            files = []
            for i, filename in enumerate(("queue-v1.json", "queue-v1.results", "recovery.ini.lock",
                                          "diagnostics/native-0123456789ab.pending",
                                          "diagnostics/report-20260101-010000-abcdef123456.log")):
                file = roots[1] / str(i) / filename
                file.parent.mkdir(exist_ok=True, parents=True)
                file.write_bytes(b"private")
                files.append(file)
            # Acknowledging the test's own pending request is allowed only on restart.
            command = r"""
$ErrorActionPreference = 'Stop'
$check = Join-Path $env:EF_SCRIPT_ROOT 'scripts/check-native-state.ps1'
$local = Join-Path $PWD 'Local/EasyFormat'
$low = Join-Path $PWD 'LocalLow/EasyFormat'
$source = Join-Path $PWD 'sample.mp4'
& $check -DataRoots $local -BeforeLaunch -Source $source -Pending
& $check -DataRoots $low -BeforeLaunch
function Assert-Blocked([string[]]$DataRoots, [string]$OtherSource) {
    try {
        & $check -DataRoots $DataRoots -BeforeLaunch -Source $OtherSource -Pending:([bool]$OtherSource)
    } catch {
        if ($_.Exception.Message -notmatch '^(Existing|Refusing)') { throw }
        return
    }
    throw 'Preflight failed to protect existing user data.'
}
Assert-Blocked -DataRoots $local
Assert-Blocked -DataRoots $local -OtherSource 'different.mp4'
foreach ($dir in Get-ChildItem -LiteralPath $low -Directory | Where-Object { $_.Name -match '^[0-9]+$' }) {
    Assert-Blocked -DataRoots @($local, $dir.FullName) -OtherSource $source
    Assert-Blocked -DataRoots $dir.FullName
}
"""
            result = subprocess.run([shutil.which("pwsh"), "-NoProfile", "-NonInteractive", "-Command", command],
                                    cwd=fixture, env=dict(os.environ, EF_SCRIPT_ROOT=str(ROOT)),
                                    capture_output=True, timeout=25)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((roots[0] / "recovery.ini").read_text(encoding="utf-8"), ini)
            for path in files:
                self.assertEqual(path.read_bytes(), b"private")

    def test_command_uses_same_quoting_and_single_file_mode_as_desktop(self):
        exe = PureWindowsPath(r"D:\中文 文件夹\EasyFormat\EasyFormat.exe")
        command = explorer_menu.launch_command(exe)
        self.assertIn(command.replace(str(exe), "' + ExplorerProgram + '"), ISS)
        self.assertIn("'MultiSelectModel', 'Single'", ISS)

    def test_test_build_never_registers_under_the_windows_shell(self):
        branches = re.search(
            r"#ifdef TestBuild\s+ExplorerRoot = '([^']+)';\s+#else\s+ExplorerRoot = '([^']+)';\s+#endif",
            ISS)
        self.assertEqual(branches.groups(), (
            r"Software\EasyFormat.InstallTest.44875B8A\SystemFileAssociations",
            r"Software\Classes\SystemFileAssociations",
        ))
        self.assertEqual(ISS.count("Software\\Classes"), 1)
        self.assertNotIn("HKLM", ISS)
        self.assertNotIn("RegDeleteKeyIncludingSubkeys", ISS)

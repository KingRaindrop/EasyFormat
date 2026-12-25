# -*- mode: python ; coding: utf-8 -*-
import json
from pathlib import Path, PureWindowsPath
from PyInstaller.utils.win32 import versioninfo

root = Path(SPECPATH).resolve().parent
release = root / 'desktop_ui/release.json'
version = json.loads(release.read_text(encoding='utf-8-sig'))['version']
numbers = tuple(map(int, version.split('.'))) + (0,)
if len(numbers) != 4 or not all(0 <= value <= 65535 for value in numbers):
    raise ValueError('Expected a three-part Windows version')
fields = {
    'CompanyName': 'EasyFormat', 'ProductName': 'EasyFormat', 'FileDescription': 'EasyFormat',
    'FileVersion': version + '.0', 'ProductVersion': version + '.0',
    'OriginalFilename': 'EasyFormat.exe', 'InternalName': 'EasyFormat',
}
win_version = versioninfo.VSVersionInfo(
    ffi=versioninfo.FixedFileInfo(filevers=numbers, prodvers=numbers),
    kids=[versioninfo.StringFileInfo([versioninfo.StringTable('040904B0', [
        versioninfo.StringStruct(key, value) for key, value in fields.items()])]),
          versioninfo.VarFileInfo([versioninfo.VarStruct('Translation', [1033, 1200])])])
icon = str(root / 'desktop_ui/assets/easyformat.ico')
locales = root / 'desktop_ui/locales'
languages = json.loads((locales / 'languages.json').read_text(encoding='utf-8'))
qt_translations = {'qtbase_' + item['qt'].lower() + '.qm' for item in languages.values()}
analysis = Analysis(
    [str(root / 'desktop_app.py')], pathex=[str(root)], binaries=[],
    datas=[(icon, 'desktop_ui/assets'), (str(root / 'desktop_ui/assets/easyformat.svg'), 'desktop_ui/assets'),
           (str(locales), 'desktop_ui/locales'), (str(root / 'CHANGELOG.md'), '.'),
           (str(release), 'desktop_ui')], hiddenimports=[],
    excludes=[
        'PySide6.QtWebEngineCore', 'PySide6.QtWebEngineWidgets', 'PySide6.QtWebEngineQuick',
        'PySide6.QtWebChannel', 'PySide6.QtQml', 'PySide6.QtQuick', 'PySide6.QtVirtualKeyboard',
        'tkinter', 'numpy', 'pandas', 'matplotlib', 'scipy', 'sqlalchemy',
        'IPython', 'pytest', 'notebook',
        # Conversion uses lxml.etree and MuPDF's native renderer. HTML parsing,
        # optional font subsetting, build tools and REPL support aren't used.
        'lxml.objectify', 'lxml.html', 'lxml.isoschematron', 'bs4', 'soupsieve',
        'fontTools', 'setuptools', 'pyreadline3',
    ],
    noarchive=False, optimize=0,
)


def desktop_asset(entry):
    path = PureWindowsPath(entry[0].lower())
    name = path.name
    if name.startswith(('qt6qml', 'qt6quick', 'qt6virtualkeyboard', 'qtvirtualkeyboardplugin')):
        return False
    if path.parent.name == 'translations' and 'pyside6' in path.parts and path.suffix == '.qm':
        return name in qt_translations
    # The Widgets UI uses raster QPainter and QtSvg. FFmpeg handles GPU
    # encoding independently. PDFs are rendered with PyMuPDF, not QPdf.
    if name in ('opengl32sw.dll', 'qt6opengl.dll', 'qt6pdf.dll', 'qpdf.dll'):
        return False
    # QtNetwork is used for QLocalSocket. Keep the Windows TLS backend,
    # and leave Python's separate libcrypto-3.dll / libssl-3.dll intact.
    return name not in ('qopensslbackend.dll', 'libcrypto-3-x64.dll', 'libssl-3-x64.dll')


analysis.binaries = [entry for entry in analysis.binaries if desktop_asset(entry)]
analysis.datas = [entry for entry in analysis.datas if desktop_asset(entry)]
pyz = PYZ(analysis.pure)
exe = EXE(pyz, analysis.scripts, [], exclude_binaries=True, name='EasyFormat',
          debug=False, strip=False, upx=False, console=False, icon=icon, version=win_version)
collect = COLLECT(exe, analysis.binaries, analysis.datas, strip=False, upx=False, name='EasyFormat')

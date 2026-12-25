# EasyFormat 许可与第三方声明

EasyFormat © 2026 EasyFormat contributors. EasyFormat 自有代码以 GNU Affero General Public License version 3 only (AGPL-3.0-only) 提供，许可全文见 LICENSE。软件没有适销性或特定用途适用性的保证。对应版本源码、构建说明和修改记录应随每个发行版提供。项目地址为 https://github.com/KingRaindrop/EasyFormat 。

EasyFormat is free software under the GNU Affero General Public License version 3 only, without warranty. You may redistribute and modify it under that license. The application uses the third-party works listed below. Each retains its own copyright and license. See LICENSE, each component's license files, and components.json in the distributed licenses directory for exact versions and upstream sources.

## Framework and document rendering

- Qt Core, Gui, Widgets, Network, Svg, translations, platform and image plugins, PySide6 Essentials, and shiboken6 are dynamically loaded. Copyright The Qt Company Ltd. and other contributors. The applicable open-source choice for these libraries is LGPL-3.0-only, with the underlying GPLv3 terms included. You may replace these libraries with compatible modified versions and reverse engineer the application to debug such modifications. See LGPL-3.0-only.txt, GPL-3.0-only.txt, https://doc.qt.io/qt-6/licenses-used-in-qt.html and https://doc.qt.io/qtforpython-6/licenses.html for third-party notices and module information.
- Qt、PySide6 和 shiboken6 动态加载。可替换兼容的库，允许为调试这些修改而进行逆向工程。随源码提供相应版本 Qt 模块和 PySide 源码获取说明。Qt 库所含的第三方组件保留各自的许可和声明。
- PyMuPDF and MuPDF, Copyright Artifex Software, Inc. and contributors. EasyFormat uses the open-source AGPLv3 option. See LICENSE, PyMuPDF/COPYING and the corresponding sources for MuPDF and its dependencies. https://pymupdf.readthedocs.io/ and https://mupdf.com/ .
- Python and its bundled libraries are distributed under their respective terms in PYTHON.txt. PyInstaller bootloader terms and exception are in pyinstaller/COPYING.txt. The Windows Microsoft runtime components retain their original Microsoft terms.
- Pillow, lxml, python-docx, openpyxl, et-xmlfile, pydantic, pydantic-core, annotated-types, typing-extensions and tzdata retain their upstream copyright notices and licenses in their respective directories. The names, versions and files are listed in components.json.

## Optional tools

FFmpeg and ffprobe, when bundled, are separate executables. The Gyan essentials build in the local test package is distributed by its upstream under GPL v3. Its original README.txt and LICENSE are stored in engines/ffmpeg when installed. This repository does not include FFmpeg executables. The external-tools build uses a separately installed version. LibreOffice and GPU drivers are external programs and are not included.

本地带引擎测试包中的 FFmpeg 和 ffprobe 由独立进程执行。其原始说明记录了构建来源及 FFmpeg 主项目提交。仅上游提交链接无法核实静态链接库和构建脚本是否齐全。公开分发优先使用外置工具版本，随包提供引擎前须核对匹配的完整源码、构建脚本及许可材料。用户独立安装的 FFmpeg、LibreOffice、显卡驱动不包含在外置工具版本中。

## Source availability

Distribute the version-matched EasyFormat source, build scripts and applicable dependency sources alongside binaries at no additional cost. See the release's source archive and dependency-source inventory. If any files are missing, contact the project via https://github.com/KingRaindrop/EasyFormat/issues without attaching private data.

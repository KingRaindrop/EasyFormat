# EasyFormat 1.0.0 第三方源码归档

在项目根目录使用 Python 3.11 或更新版本运行。第一条命令通过 HTTPS 获取缺少的文件，第二条命令离线复核压缩包和清单。

```powershell
python -B scripts/fetch-component-sources.py
python -B scripts/fetch-component-sources.py --verify-only
```

本次保存于 `releases/third-party-sources-1.0.0/` 的 19 个原始压缩包覆盖 20 个组件，合计 344,047,088 字节，全部通过上游 SHA-256 和文件大小核验。目录中的 `manifest.json` 按文件记录组件、版本、公开下载地址、校验值出处、字节数、实际 SHA-256 和核验状态。脚本保留压缩包原貌，不解压、不执行、不上传。公开安装包不含 FFmpeg，静态引擎源码及构建脚本尚未核齐。构建时用于压缩便携包的 py7zr 不在本清单范围内。

| 组件 | 版本 | 原始压缩包 | SHA-256 出处 |
|---|---|---|---|
| qtbase | 6.11.1 | qtbase-everywhere-src-6.11.1.zip | [Qt](https://download.qt.io/archive/qt/6.11/6.11.1/submodules/qtbase-everywhere-src-6.11.1.zip.sha256) |
| qtsvg | 6.11.1 | qtsvg-everywhere-src-6.11.1.zip | [Qt](https://download.qt.io/archive/qt/6.11/6.11.1/submodules/qtsvg-everywhere-src-6.11.1.zip.sha256) |
| qtimageformats | 6.11.1 | qtimageformats-everywhere-src-6.11.1.zip | [Qt](https://download.qt.io/archive/qt/6.11/6.11.1/submodules/qtimageformats-everywhere-src-6.11.1.zip.sha256) |
| qttranslations | 6.11.1 | qttranslations-everywhere-src-6.11.1.zip | [Qt](https://download.qt.io/archive/qt/6.11/6.11.1/submodules/qttranslations-everywhere-src-6.11.1.zip.sha256) |
| PySide6、shiboken6 | 6.11.1 | pyside-setup-everywhere-src-6.11.1.tar.xz | [Qt for Python](https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.11.1-src/pyside-setup-everywhere-src-6.11.1.tar.xz.sha256) |
| PyMuPDF | 1.27.2.3 | pymupdf-1.27.2.3.tar.gz | [PyPI 的 sdist 元数据](https://pypi.org/pypi/PyMuPDF/1.27.2.3/json) |
| MuPDF | 1.27.2 | mupdf-1.27.2-source.tar.gz | [MuPDF 官方归档](https://mupdf.com/downloads/archive/SHA256SUMS) |
| pydantic | 2.9.0 | pydantic-2.9.0.tar.gz | [PyPI](https://pypi.org/pypi/pydantic/2.9.0/json) |
| pydantic-core | 2.23.2 | pydantic_core-2.23.2.tar.gz | [PyPI](https://pypi.org/pypi/pydantic-core/2.23.2/json) |
| annotated-types | 0.7.0 | annotated_types-0.7.0.tar.gz | [PyPI](https://pypi.org/pypi/annotated-types/0.7.0/json) |
| typing-extensions | 4.15.0 | typing_extensions-4.15.0.tar.gz | [PyPI](https://pypi.org/pypi/typing-extensions/4.15.0/json) |
| Pillow | 12.2.0 | pillow-12.2.0.tar.gz | [PyPI](https://pypi.org/pypi/Pillow/12.2.0/json) |
| lxml | 6.1.1 | lxml-6.1.1.tar.gz | [PyPI](https://pypi.org/pypi/lxml/6.1.1/json) |
| python-docx | 1.2.0 | python_docx-1.2.0.tar.gz | [PyPI](https://pypi.org/pypi/python-docx/1.2.0/json) |
| openpyxl | 3.1.5 | openpyxl-3.1.5.tar.gz | [PyPI](https://pypi.org/pypi/openpyxl/3.1.5/json) |
| et-xmlfile | 2.0.0 | et_xmlfile-2.0.0.tar.gz | [PyPI](https://pypi.org/pypi/et-xmlfile/2.0.0/json) |
| tzdata | 2026.2 | tzdata-2026.2.tar.gz | [PyPI](https://pypi.org/pypi/tzdata/2026.2/json) |
| PyInstaller（引导程序） | 6.20.0 | pyinstaller-6.20.0.tar.gz | [PyPI](https://pypi.org/pypi/PyInstaller/6.20.0/json) |
| CPython | 3.13.11 | Python-3.13.11.tar.xz | [Python.org SPDX](https://www.python.org/ftp/python/3.13.11/Python-3.13.11.tar.xz.spdx.json) |

PySide6-Essentials 和 shiboken6 共用 [Qt for Python 的源码树](https://doc.qt.io/qtforpython-6/building_from_source/index.html)。PyPI 各条目采用对应版本的 sdist。CPython 采用 [Python 3.13.11 发布页](https://www.python.org/downloads/release/python-31311/)的 XZ 源码包，SPDX 清单和 [Sigstore 元数据](https://www.python.org/ftp/python/3.13.11/Python-3.13.11.tar.xz.sigstore)所列 SHA-256 一致。上述核验只涵盖所列压缩包与上游公布的摘要是否一致，未执行签名验证或从源代码重新构建二进制文件。

脚本固定使用本次从上游取得的 SHA-256 和大小。重复运行会先核验已存在的文件，任何不匹配都会报错并保留已有文件。若目录中存在此前的 7 项清单，脚本仅在旧记录完全一致且 19 个压缩包全部通过核验后才会原子替换清单。升级依赖时应重新核实版本、下载地址、长度和上游校验值，并使用新版本的独立目录。

# EasyFormat 界面语言

首次启动或选择「跟随系统」时，[i18n.py](../desktop_ui/i18n.py) 使用 Qt 返回的首选系统界面语言，优先匹配区域，再匹配同一语言。当前所有中文地区显示简体中文，未支持的语言回退到英文。用户明确选择的语言优先于系统，偏好保存在当前用户的 `QSettings("EasyFormat", "EasyFormat")` 下的 `appearance/language`，值为 `system` 或注册的语言代码。

主题色用单独的 `appearance/accent` 键保存稳定名称（例如 `gold`），显示名称取自 [accents.py](../desktop_ui/accents.py)。程序诊断保存异常阶段、原因标识和经过筛选的堆栈，在查看时按当前语言生成提示。转换引擎的错误码和返回值保持原值。

## 增加桌面语言

1. 在 [languages.json](../desktop_ui/locales/languages.json) 添加语言代码、以该语言显示的名称和 Qt 翻译文件后缀。例如添加法语时，增加 `"fr": {"name": "Français", "qt": "fr"}`。设置页会自动列出它。
2. 在 `desktop_ui/locales/fr/` 新建 UTF-8 JSON 文件。参考 [en](../desktop_ui/locales/en) 下的 `desktop.json`、`main.json`、`parameters.json`、`core.json`、`appearance.json`、`diagnostics.json`、`failures.json`、`session.json`，保留中文键，只修改值。文件中的对象会按文件名顺序合并。避免重复键。未翻译的条目使用英文，英文也不存在时使用源文。保留所有命名占位符，可根据语序调整位置。
3. [打包脚本](../scripts/EasyFormat.spec) 自动包含语言目录，按 `qt` 值保留 PySide6 提供的 `qtbase_*.qm`。若 Qt 未提供相应翻译，Qt 标准控件使用默认英文。Windows 自带的文件选择框仍由系统决定语言。
4. 运行下方测试，切换到新增语言，检查最小窗口、长错误提示、资源页和文件队列。新增语言时同步补充该语言的匹配和显示断言。

```powershell
python -B -m unittest tests.test_i18n tests.test_core_translation tests.test_explorer_menu tests.test_installer_menu
python -B -m tests.ui_language_smoke
```

## 添加新文案

- 桌面控件用 `tr("封装器（{count}）", count=len(muxers))` 这类调用，在创建或刷新时翻译。避免在模块导入时生成翻译后的常量。
- [控制器](../desktop_ui/controller.py) 保留请求、报告、队列和未翻译的错误数据。工作台通过 `message(text)` 匹配内核已生成的文本。含动态字段的源模板需先登记在英文 `core.json`。路径、真实文件名、轨道标题以及第三方工具的原始诊断保持原值。
- [设置页](../desktop_ui/settings.py) 保存语言后仅重建界面。切换时保留同一个控制器和任务，覆盖确认仍与原来的文件及版本绑定。切换语言不会重写资源管理器注册项。需要更新右键菜单文字时，在新语言下关闭再开启此选项。

## 安装向导

安装向导根据 Windows 界面语言选择 Inno Setup 语言资源。「立即安装」「修复安装」「覆盖升级」与「取消」使用相同的标准按钮样式。[向导](../scripts/installer/wizard.iss) 根据当前安装状态，分别用 `ActionInstall`、`ActionRepair` 或 `ActionUpdate` 设置原生 `NextButton` 的文字。

新增安装器语言时，在 [EasyFormat.iss](../scripts/installer/EasyFormat.iss) 登记对应的语言文件，在 [messages.iss](../scripts/installer/messages.iss) 补齐语言选项、消息和按钮文案，保留 `%1`、`%2`、`%n` 等标记。同步更新[安装器测试](../tests/test_installer_menu.py)，并参考[验收说明](../scripts/packaging.md)检查按钮文字、路径选择、修复、升级、卸载和右键菜单。

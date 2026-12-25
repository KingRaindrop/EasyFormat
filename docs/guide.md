# EasyFormat 使用与开发指南

[返回中文首页](../README.md) · [English overview](../README.en.md)

EasyFormat 是 Windows 原生桌面应用。界面使用 PySide6 和 Qt Widgets，在本机管理视频、音频、图片和文档的转换任务。音视频内核也可通过 Python 或命令行独立调用。

**[下载 EasyFormat](https://github.com/KingRaindrop/EasyFormat/releases/latest)**

在发布页选择 `EasyFormat-Setup-1.0.0.exe` 安装包（Windows x64）。首次公开发布的主程序和安装包均未签名，可用同页的 `SHA256SUMS.txt` 核对文件。安装包不含 FFmpeg 和 ffprobe。

**首次转换前请配置引擎。** 桌面版启动任何批次前都要检测到 FFmpeg 和 ffprobe，包括只处理图片或文档的批次。请将 `ffmpeg.exe` 和 `ffprobe.exe` 放在同一目录，在「设置 → 常规与引擎」中选择该目录。若该目录已加入系统 PATH，重新启动 EasyFormat 即可检测。

[版本说明](../CHANGELOG.md) · [桌面架构与实测](desktop-performance.md) · [构建与发布](windows-release-171.md) · [许可](../LICENSE) · [问题反馈](https://github.com/KingRaindrop/EasyFormat/issues)

EasyFormat 自有代码按 **AGPL-3.0-only** 开源。请保留许可和版权声明，分发修改版时提供相应源码与构建脚本。参阅[第三方声明](../THIRD_PARTY.md)和[依赖源码归档说明](component-sources-171.md)。本项目采用 Qt Widgets，选择在本机完成转换。反馈前请移除文件路径、账号、密钥及私人素材。

**v1.0.0 已发布**　长视频编码只要仍有进展就会继续运行。转换完成后，程序会核对时长与帧数，覆盖前抽查首尾，存疑时保留原件。自动调度遵守进程可用的逻辑核心。查看[本版验证范围和未完成项目](release-171.md)、[硬件测试](hardware-171.md)和[受限内存测试](fixed-thread-171.md)。

**更新与反馈**　打开「设置 → 关于」查看更新日志、许可和项目源码，或反馈问题。点击「检查更新」可查询 GitHub 上的最新稳定版。检查时不会发送文件、路径或诊断记录。若有新版本，可前往发布页自行下载安装。

> 当前源码已移除每日自动检查。仍在使用 v1.0.0 的用户如曾开启此功能，可在「设置 → 关于」取消勾选「每天自动检查稳定版」。

## 章节导航

- **桌面操作**　[启动与安装](#启动桌面版) · [批量处理](#批量处理) · [转换与资源](#转换与资源) · [输出与覆盖](#输出到原文件夹与覆盖原文件) · [断点续转](#断点续转) · [右键菜单](#在资源管理器中右键打开)
- **音视频设置**　[三种操作](#三种操作) · [调整音乐参数](#调整音乐参数) · [单独选视频编码](#单独选视频编码) · [视频高级设置](#视频高级设置) · [CPU 线程与分段](#cpu-编码线程与单文件分段) · [硬件加速与自动并发](#硬件加速与自动并发)
- **开发与验证**　[数据流](#数据怎么流动) · [双语影片示例](#用一部双语影片检验这套设计) · [接入代码](#接入代码) · [命令行](#命令行) · [格式与错误](#格式错误与输出边界) · [验收与交接](#验收与交接)

<a name="启动桌面版"></a>

## 0. 启动桌面版

**主题色**　打开「设置 → 外观」，在 16 色面板里点选颜色。按钮、选中项、进度条和工作台图案会立即更新，重启后保留。所有颜色都支持暗色模式。点「恢复默认色」可换回暖阳金。警告、失败和成功提示保持各自的状态色。

以下性能对比沿用开发期的内部版本号，方便核对原始测试记录。公开发行从 v1.0.0 开始。

**1.7.0 实时调度与断点恢复**　智能分配根据实测编码帧率调整后续线程与分段，速度未稳定提升就回退。符合条件的本地 MP4 可校验后原位续转。新版还会合并文件写入、共享 NVENC 检测用的 CUDA 设备，并在确认首轮超出目标体积时提前重试。本机两分钟 4K 样片的 CPU 智能模式从 79.80 秒降至 69.43 秒，平均 CPU 占用有所上升。固定 14 线程耗时增加约 3.9%。[实测、适用条件及限制](<desktop-performance.md>) · [测试记录](<video-performance-170.json>)

**1.6.0 低写入转码**　符合条件的 H.264 + AAC 串行任务可共用视频断点和 MP4 成品数据。与 1.5.0 同机复测，5 分钟 4K 视频的 14 线程 CPU 转码平均耗时从 183.11 秒降至 161.43 秒，FFmpeg 峰值工作集增加约 4.3%。4K NVENC 的平均 CPU 占用有所下降。三组任务的进程逻辑写入字节减少 49.6% 至 49.8%，写操作次数增加。动态并行分段、旧版断点与复杂封装继续使用常规合并。详见[适用条件、实测和版本对比](<desktop-performance.md>)与[测试记录](<video-performance-160.json>)。

**1.5.0 单视频转换**　减少长视频重复读取、分段预解码和不必要的 GPU 缩放。在 5 分钟的 1080p 与 4K 合成视频上进行 16 次转码，同一编码器和分辨率的成品 SHA-256 完全相同。与 1.4.0 相比，主程序及其 FFmpeg、ffprobe 子进程合计逻辑读取量减少 42.6% 至 51.8%，逻辑写入量基本持平。两轮 NVENC 均更快，CPU 耗时波动较大。[完整数据与复现方法](<desktop-performance.md>) · [测试记录](<video-performance-150.json>)

**1.4.0 批量转换**　千图测试中，导入、预览、批量改格式和转换合计从 8.32 秒降至 6.12 秒。变化集中在批量预览。主程序逻辑写入字节减少 62.6%，CPU 用时减少 23.5%。单个短视频的转换耗时基本持平。以上为 6 对同机测试的中位数，逻辑写入量受系统缓存影响，物理磁盘流量未测量。[查看样本、测量范围及完整对比](<desktop-performance.md>) · [原始记录](<performance-140.json>)

**崩溃后恢复**　意外退出后重新打开，程序会恢复视频、音乐、图片和文档的队列、转换设置、优先级和输出位置。选择「继续转换」会先核验文件，再处理上次已提交但未完成的任务。选「仅恢复队列」可先检查或修改参数。点「不恢复队列」只清除队列记录，保留原件、成品与视频断点。[新旧版本实测](<desktop-performance.md>)

不会自动覆盖原件。已完成的任务会跳过，尚未提交、已变更或只有部分输出的项目需人工核对。视频能复用的分段会继续使用，其余任务从头开始。队列信息和源文件路径只保存在本机，正常退出后清除这份队列记录。记录损坏、写入失败或断电时可能无法恢复最新进度。

**异常提示**　启动失败、界面或后台任务中断时，程序会尽可能说明原因和建议操作。底层崩溃若留下有效记录，下次启动会显示提示。查看「设置 → 常规与引擎 → 诊断记录」可复制诊断详情。最近 5 条报告仅存本机，不自动上传。强制结束、断电等情况可能没有可用记录，无法确定原因时会明确说明。

**转换失败**　选中队列中的失败项，查看错误码、引擎诊断和可用的处理建议。工具异常退出与桌面程序崩溃分开处理。例如 FFmpeg 返回 0xC0000005 时会提示无效内存访问，建议使用硬件加速的用户改用 CPU 编码重试。该状态码本身无法判断是驱动、输入数据还是工具内部的问题。

**界面语言**　首次启动跟随 Windows 显示语言。中文系统使用简体中文，英文和其他暂未支持的系统语言使用英文。点击右上角设置图标，进入「常规与引擎 → 界面语言」，可选「跟随系统」「简体中文」或「English」。切换立即生效，保留当前队列、转换参数和运行中的任务。安装版与便携版共用当前用户的偏好。

**English**　EasyFormat follows your Windows display language by default. Select **Settings → General and engines → Interface language** to switch between **Follow system**, **简体中文** and **English**. Changes take effect immediately. Choose an accent under **Settings → Appearance**. Review recent application errors in **Settings → General and engines → Diagnostic logs**. Open **Settings → About** to view license notices or select **Check for updates** to query GitHub manually.

切换界面语言不修改文件名、源文件元数据或实际输出位置，默认子目录仍为「已转换」。安装向导按系统语言显示。若要更新已启用的资源管理器菜单文字，请在切换语言后关闭再开启该选项。[扩展翻译和验证方法](<localization.md>)

**安装**　初次安装默认位于当前用户的 `%LOCALAPPDATA%\Programs\EasyFormat`，可以点「浏览」指定任意可写的本地空目录。可选桌面和开始菜单快捷方式，以及资源管理器右键的「用 EasyFormat 打开」。安装页会显示所需空间和磁盘余量，复制期间显示进度与预计剩余时间。
- 安装约需 137 MB。安装器不会下载 FFmpeg 或修改系统 PATH。程序启动后会检测外部工具的兼容性。
- 更新前请先退出 EasyFormat。再次运行新版安装程序会在原目录覆盖升级，保留设置和未完成任务。同一版本可以修复缺失或损坏的程序文件。需要更换安装目录时，请先卸载。
- 从 Windows「设置 → 应用 → 已安装的应用」卸载 EasyFormat，也可运行安装目录里的 `unins000.exe`。卸载会一并清理用户偏好、缓存、续转记录、可验证的断点分段、主题色偏好、本地诊断记录、队列快照及结果日志。原文件、成品、其他个人文件和外部工具保留。已丢弃记录且未建索引的分段无法自动定位。
- 若安装程序所在文件夹被 Windows 标记为低完整性，请使用普通用户下载目录中的安装包。

**从源码启动**　在项目根目录安装[桌面依赖](<../requirements-desktop.txt>)，然后启动工作台。

```powershell
python -m pip install -r requirements-desktop.txt
python -B desktop_app.py --tools-dir ".\tools\ffmpeg\bin"
```

如果引擎随附在 `engines/ffmpeg/bin`、设置了 `FORMAT_FACTORY_FFMPEG_DIR`，或已在 `PATH`，可省略 `--tools-dir`。在设置中也能浏览并确认自定义引擎目录。启动时可用 `--open "D:\素材\样片.mkv"` 把指定文件加入队列。

**应用图标**　[SVG 源图](<../desktop_ui/assets/easyformat.svg>)采用暖黄圆角底、石墨色折角文件和一对反向箭头。[Windows ICO](<../desktop_ui/assets/easyformat.ico>) 包含 16 至 256 px 共 14 种尺寸，另有 [1024 px PNG](<../desktop_ui/assets/easyformat.png>)。调整 SVG 后运行 `python -B scripts/build-icon.py` 可更新桌面资源。打包时会核对 EXE 内嵌图标与 ICO 是否一致。

**构建安装版**　使用 Inno Setup 7 和 [build-installer.ps1](<../scripts/build-installer.ps1>) 打包同一份原生程序。详见[构建与回归测试](<../scripts/packaging.md>)。

**构建便携版**　在 Windows 的 PowerShell 7 中安装 PyInstaller 后运行 [build-native.ps1](<../scripts/build-native.ps1>)。可通过 `-FfmpegDirectory` 指定本机 FFmpeg 原始发布目录和许可说明。不传该项可以生成不含 FFmpeg 的便携包。使用构建工具 py7zr 生成 7z 固实包并独立解压核验。详见[打包与校验](<../scripts/packaging.md>)和[便携版使用说明](<../scripts/便携版使用说明.txt>)。

在窗口中点击「添加文件」，或从资源管理器把文件拖入桌面窗口。音视频默认选择「原样提取」，图片和文档直接显示可选输出格式。选中文件后，可在右侧调整模式、目标格式和轨道。只有已就绪的本地文件会参与批量转换。正式安装版和便携版均隐藏「查看示例」，源码模式仍可使用示例调试。右上角可切换亮色和暗色，或打开工具诊断。正常退出后，未完成的视频仍可通过视频恢复列表手动找回。

<a name="批量处理"></a>

**批量处理**　队列和单个批次最多支持 1,000 个本地文件。每页显示 20 项，转换会包含其他页的就绪文件。想一次转换全部文件，请等分析和预览完成后再开始。
- 配置好一个文件后，点击「应用到同类」，可一次修改其他视频、音乐、图片或同扩展名文档的格式与编码参数。确认前可展开查看文件列表。每个文件按自己的默认轨道重新预览，已手动选轨、已恢复或已经写出成品的文件会跳过。
- 在队列里右键点「优先转换」，下一批先提交标记过的就绪文件。优先组与普通组各自保留原顺序。右键点「取消优先」可还原。运行期间不能切换此标记，重启后标记清除。

<a name="转换与资源"></a>

**设置 → 转换与资源**　查看 CPU、内存与 GPU 视频编码负载。修改保存到本机，从下一批生效，已有任务继续使用启动时的设置。
| 选项 | 默认值 | 调节范围和作用 |
| --- | --- | --- |
| 转换优先级 | 正常 | 最低、低于正常、正常、高于正常。调整 Windows 对音视频 FFmpeg 转换进程的调度优先级。 |
| CPU 占用上限 | 100%（不限） | 1%–99% 时，整批音视频 FFmpeg 转换、分段和合并进程共享该额度。界面、探测、图片和文档处理不计入。 |
| 批次并发 | 最多 4 项 | 可选 1–8 项，同时受处理器数量、实时负载和任务类型约束。 |
| GPU 并发 | 最多 2 项 | 可改为逐个转换。 |
| GPU 编码负载阈值 | 80% | 可选 1%–100%。达到阈值或无读数时暂缓追加 GPU 任务。空闲队列允许首项运行，单个任务仍可超过阈值。 |

转换时还要使用其他软件，可以先试「低于正常」、CPU 上限 50% 和 GPU 逐个转换。需要还原时点击「恢复资源默认值」。

切换操作模式、格式或视频编码时，每行只绘制一个滑动的选中框，旧位置随即恢复背景。调整窗口宽度或连续反向点击时，选中框按当前按钮位置继续滑动，不会因滚动条出现而跳到终点。重新计算同一文件时，逐轨预览暂时保留原区域所需的高度，避免先收起再撑开；旧计划的动作和输出信息不会继续显示。可在设置中关闭「操作模式和格式切换动画」；Windows 关闭动画效果时也不播放。旧版切换动效参考。

导入并选中文件后，点击右侧「源文件详情」或在队列里右键「查看源文件详情」。提供「分组详情」和「文本报告」，可复制完整报告，且不改变转换设置。

- **视频：**编码／FourCC、Profile／Level、画面与编码尺寸、SAR／DAR、平均与基准帧率、轨道码率、扫描方式、像素格式、位深和色彩参数。
- **音频：**编码、轨道码率、采样率、声道数与布局、探测到的样本格式，以及文件实际报告的采样位深。
- **封装与轨道：**格式族、时长、总码率、轨道与章节、适用的标题、语言和标记。图片和文档仍显示各自的适用属性。

未探测到的数据标为「未报告」。源文件的平均／基准帧率不是实时播放帧率；滤镜链、DirectSound／视频渲染器或 NV12 播放输出不是源文件数据，不会推测或填入报告。同一右键菜单中的「从队列移除」不会删除源文件。

- 原生工作台参考 [Material 3](https://m3.material.io/)，默认使用暖阳金主色，另有 15 种可选配色。逐轨预览用文字和颜色标明复制、重编码和拦截。左侧队列与右侧预览可独立滚动，底部保留输出操作。
- [格式分类和扩展路线](<format-guide.md>) / [可筛选目录](<format-catalog.csv>)：区分现有 Windows 版本的输入、输出预设和未来候选格式。
- [桌面工作台](<../format_core/workbench.py>)在开始转换前重新探测文件并比对预览指纹。批次在后台线程执行，Qt 界面每 100 毫秒读取一次新增事件。请只处理可信来源的媒体。

### 输出到原文件夹与覆盖原文件

默认写入每个源文件旁的「已转换」子目录。点击底部的 **原文件夹**，就能把成品分别放到各个文件的原目录。点「更改」可为批次指定统一目录，点「默认」恢复原设置。
- **保留原文件**　默认行为。已有同名文件时，自动加上 ` (2)`、` (3)` 等序号。
- **覆盖原文件**　只在「原文件夹」下显示。勾选后须逐批确认，恢复任务也需重新授权。先生成并校验成品，然后将原件移到 Windows 回收站。成功后在队列中提示如何找回，清空回收站前可还原原件。若同名成品仍在原位，还原前请先将它移开。
- **同扩展名**　例如 MP4 转 HEVC MP4，保留原文件名。**改扩展名**时，新文件使用目标扩展名，例如 MKV 转 MP4。如果目标名称被其他文件占用，成品会自动编号。
- **保护范围**　不可用的回收站、非固定盘、无法建立安全硬链接等情况会保留原件并另存。原样提取、部分轨道、多输出、PDF 拆页及动画图片转静帧不支持覆盖。请留意文档转纯文本和活动工作表转 CSV 可能丢失的内容。

命令行 `run --source-folder` 输出到各自的原目录。再显式传入 `--overwrite-source` 即表示确认本批次覆盖。`--source-folder` 与 `--out-dir` 互斥。工作台对应参数为 `source_folder` 和 `overwrite_source`，都默认关闭。请以 `published` 事件的最终路径与 `source_notice` 为准。

### 断点续转

转换时自动保存完成的视频分段。取消后可点「继续转换」。正常退出并重启后点击 **恢复到队列**，核对设置和输出位置，再点「转换就绪文件」。程序不会自行开转。「忽略」只清除这组恢复记录。在命令行中再次使用相同的源文件、转换设置和输出位置也可复用断点。
已启用 CPU 分段的任务和符合条件的 60 秒及以上 CPU 或 GPU 视频可以续转。要求单条固定帧率视频轨、保持原帧率且能使用 MP4 分段。未完成的段会重算，最后统一处理音频、封装和校验。变帧率、多视频轨、改帧率以及未分段的短片等从头处理。

输出目录下的 `.easyformat-resume` 含已编码的画面，请选用可信的本地目录并留出磁盘空间。成品写出后自动清理本任务的断点。放弃续转时，请先停止该目录的全部任务，再按需手动清理。更改输入、参数、引擎或输出目录可能让旧断点失效。

### 在资源管理器中右键打开

1. 启动 EasyFormat，点击右上角「设置」，打开 **资源管理器右键菜单**。首次默认关闭，无需管理员权限。
2. 在资源管理器里右击**单个受支持的文件**。Windows 11 在「显示更多选项」中选 **用 EasyFormat 打开**。同一 Windows 用户的当前登录会话中，已有工作台会被唤起，文件加入原队列；只有工作台未运行时才打开新窗口。若当前正在转换，新文件会等本批次结束后再导入，不打断当前任务，也不自动开始下一批。双击默认软件不变，文件夹和桌面空白处不显示此菜单项。
3. 回到设置关闭开关可移除本应用的菜单；移动了程序目录后，重新开启可以更新菜单中的路径。便携版建议在移动或移除文件夹前先关闭菜单。

<a name="三种操作"></a>

## 1. 三种操作，不混用「无损」

| 请求 | 内核承诺 | 例子 |
|---|---|---|
| `remux` 换封装 | 默认选中全部轨道。每条都必须能复制到目标容器；不能就阻止整项任务，不自动转码或舍弃轨道。 | 只含 H.264 + AAC 的 MKV → MP4，两轨均 `copy`。若另有 ASS 字幕则阻止；调用方可改用 MKV，或明确排除字幕后重新规划。 |
| `extract` 原样提取 | 只复制选中的音轨，不解码、不重采样、不混音、不调整音量。默认全部音轨，每轨单独输出。 | 原轨 AAC → M4A、ALAC → M4A、FLAC → FLAC、MP3 → MP3、Opus → Opus。想把 AAC 原样提取成 MP3 会被拒绝。 |
| `transcode` 明确转码 | 预览标出每条轨道的 `copy` / `encode`。压视频不等于压音频；视频转码的音轨默认仍复制，只有显式设置 `encode_audio=True` 才重编码。 | H.264 + AAC → WebM：保留 AAC 的请求被拦；显式同意音频转码后，才生成 VP9 + Opus 计划。单独把音轨转成 MP3 也须发起 `transcode` 请求。 |

### 调整音乐参数

选中音乐文件，切换到「明确转码」。桌面版默认选中 FLAC，可以改选 WAV、MP3 或 M4A。设好采样率和声道后，逐轨预览会并排显示源参数与计划动作。
- **192 kHz 转 44 kHz**　选 FLAC 或 WAV，再选 44 kHz（44,000 Hz）。常用音乐采样率 44.1 kHz（44,100 Hz）是单独的选项，四种音频格式均支持。
- **码率与声道**　MP3、M4A 可选目标码率，例如 192 kbps。声道可选自动、单声道或立体声。点击「重置」可清除音频调整。切换格式时，不适用的参数会清除。
- **视频中的音轨**　默认保留原音频。勾选「重新编码音频」后才能调节，WebM 的 Opus 输出采样率为 48 kHz。「原样提取」和「换封装」保留原参数。

### 单独选视频编码

添加视频后，选「明确转码」，先选**封装格式**，再选**视频编码**。例如 H.264 MP4 → HEVC MP4：选 `MP4` 和 `HEVC (H.265)`，在逐轨预览中确认视频显示 `ENCODE · HEVC (H.265)`、兼容的音轨仍显示 `COPY`。选择「换封装」时不会重新编码，因此没有这个选项。

| 封装格式 | 可选视频编码 | 未显式选择时的默认编码 |
|---|---|---|
| MP4、MKV | H.264、HEVC、AV1、VP9 | H.264 |
| MOV | H.264、HEVC | H.264 |
| WebM | AV1、VP9 | VP9 |

不兼容的组合、当前 FFmpeg 不提供的编码器都不可选。能写出文件不等于所有播放器都能播放该组合；需要较广设备兼容时优先考虑 MP4＋H.264。音轨若不兼容目标封装，例如 WebM 不能原样写入 AAC，本次任务会被拦截，需另选容器、明确排除音轨，或主动开启音频重编码。

这里的「原样」是**对所选音轨不再编码，不增加一道有损压缩**，不是承诺新文件逐字节等于旧文件。容器头、包的包装、时间戳、起止裁切标记和标签可能不同；把已有损耗的 AAC 转成 WAV/FLAC 不能补回音质。

### 视频高级设置

在「明确转码」中选 MP4、MKV、MOV 或 WebM，再点「视频高级设置」右侧的「展开设置」。默认保留原始分辨率和帧率，编码预设为均衡。点「重置」可恢复这组视频参数，保留当前编码器和音轨设置。

| 模式 | 适用场景 |
|---|---|
| 智能控制体积 | 默认选项。综合原文件大小、视频码率、输出分辨率、帧率和音轨开销，尽量保留画质，避免体积增大。 |
| 跟随源码率 | 每条视频轨道使用其源平均码率。缺失时尝试按容器大小和其他轨道估算。 |
| 可变码率 VBR | 每条视频轨道可按画面复杂度调节用量，指定的 kbps 为平均目标。 |
| 恒定码率 CBR | 按所填 kbps 尽量稳定输出，实际码率仍受编码器和片长影响。 |
| 目标文件大小 | 将输入的 MB 作为整个文件的上限，包含音频、字幕和封装。1 MB 等于 1,000,000 字节。 |
| 恒定质量 | 使用 1 到 51 的质量参数，数字越小通常越清晰。不同编码器的数值不可直接比较，复杂画面可能显著增加体积。 |

还可以选择速度优先、均衡或画质优先，调整为 4K、1080p、720p 或自定义宽高。宽和高均须为 64 到 8192 之间的偶数。原生窗口的分辨率预设会跟随横竖方向，等比缩放后按需补黑边。帧率可选原始、60、30、24 或自定义 1 到 240 fps，支持小数。

设置变化会刷新预计体积、压缩率、用时和视频总码率。压缩率表示相对源文件节省的百分比，预计变大时会标明增幅。转换中按实测速率更新剩余时间，按已写出字节和进度修正体积。完成后显示实际结果。缺少必要信息时显示「—」。

**体积与画质的取舍**　MP4 和 MOV 预算会参考视频和 AAC 索引开销。部分单视频任务在首轮编码中确认实际数据已超限时，会提前结束本轮。智能模式和目标文件大小模式在超限时最多降低码率重试两次，重试会增加耗时。智能模式仍超限会保留最小的完整成品并提示。指定大小模式仍超限会报告错误且不写出成品，可适当提高上限或减少音轨。重新编码可能损失画质。如只需更换容器且轨道兼容，选择「换封装」可免去重编码。

### CPU 编码线程与单文件分段

打开「明确转码」，将「视频加速」改为「CPU 软件编码」，展开「视频高级设置」。默认勾选「智能分配线程和分段」。
程序先按片长、分辨率、帧率和编码器选择初始方案。转换期间约每半秒测一次 CPU 和内存，估算其他程序的占用时会扣除本任务的 FFmpeg 进程。可以在进度区查看当前负载、线程预算、并行目标、实际编码段数和调整次数。

- 进度区的实测 FPS 只统计本次新编码的帧。素材够长且负载稳定时，会在资源预算内尝试调整线程或并行段数，连续两个采样窗口均提速至少 5% 才保留。设置 CPU 占用上限时不进行这类尝试。
- 其他任务持续繁忙时，Windows 版会收紧本次转换可用的逻辑核心数，空闲后逐步恢复。短时波动会被过滤。
- 适合分段的长片还会调整后续片段的编码线程数和同时并行的段数，必要时合并尚未启动的相邻片段。最多同时编码 8 段，全片的总段数可以更多。调整不会重算已完成的部分。
- 已经启动的片段沿用原有编码线程参数。整片转换期间仅调节可用核心数。手动设置和硬件编码保持原有行为。

取消勾选后可手动设置。

- **CPU 编码线程数**可设 1 至 64。输入 0 时由编码器自动分配。它控制每条视频轨的编码线程，解码、滤镜、封装和音频仍可使用额外线程。
- **单文件分段并行**可关闭或选 2 至 8 段。各段共享编码线程预算，手动设置须至少等于段数。例如 8 线程、4 段时每段分配 2 个编码线程。HEVC 各段统一向下取整，避免分段参数不兼容。
- 分段适用于保持原始帧率的单条固定帧率视频轨。调整帧率或选择多条视频轨时，智能模式会整片转换。手动模式下请关闭分段。音频和其他保留的轨道在合并时统一处理，大小限制针对整个成品。
- 分段会使用额外内存和临时磁盘空间，可能改变压缩率。智能选择按实测经验估计，特定素材上手动设置可能更快，详见[本机实测](desktop-performance.md#cpu-编码线程与单文件分段)。

### 硬件加速与自动并发

工作台的「视频加速」默认自动选择。首次检查引擎时，程序用临时生成的画面实际试编码。设置中可查看各厂商通过验证的编码器，更新驱动或更换 FFmpeg 后可重新检测。

- 对所选视频编码，自动模式依次考虑 NVIDIA NVENC、Intel QSV、AMD AMF 和 CPU。小尺寸或宽高为奇数的视频优先使用可用的软件编码器。也可指定 CPU 或可用的硬件后端。
- 选中硬件编码器后会自动尝试 **GPU 全流程**。单视频轨 H.264、HEVC、AV1、VP9 的常见 4:2:0 输入可由同一设备解码、按需缩放并编码。无需另开开关。转换期间和完成后，在「视频高级设置」查看路径，例如「NVDEC 解码 → CUDA 缩放 → NVENC 编码」。
- 「CPU + GPU 协同」表示先在 CPU 处理画面，再交给原定的硬件编码器。程序会标出原因。多视频轨、带旋转信息、隔行或特定补边需求的素材会走这条路径。若硬件解码或滤镜在执行中失败，程序会检查源文件，必要时从头重试一次。无法使用选定的编码器时会报告错误。
- GPU 全流程只针对视频画面。音频处理、封装、校验和任务调度仍需 CPU。首次 CUDA 缩放可能要等待驱动编译滤镜，速度与成品大小因设备、素材和设置而异。[支持范围和对照实测](desktop-performance.md#gpu-全流程加速)
- 工作台每批从 1 项开始，按 CPU、可用内存及 GPU 视频编码负载逐步增加，默认最多 4 项，视频转码和图片合计最多 2 项。负载上升时减少新任务，已开始的转换继续运行。CPU 智能分配、手动分段、文档与动图转码任务单独执行。参见[调度实现](<../format_core/scheduler.py>)。

<a name="数据怎么流动"></a>

## 2. 数据怎么流动

[启动器](<../desktop_app.py>)创建 [Qt 主窗口](<../desktop_ui/window.py>)。[控制器](<../desktop_ui/controller.py>)在进程内调用工作台，按文件类型分派给[图片](<../format_core/image_core.py>)、[文档](<../format_core/doc_core.py>)或音视频内核。下图展示音视频任务从探测到发布的过程。

```text
本地文件 ──ffprobe──► MediaInfo（容器、所有轨道、章节、文件快照）
                          + Request（用户意图）+ Capabilities（当前工具能力）
                          │
                     make_plan：纯函数，不读写文件
                          ├── issues：阻塞原因 + 绝对轨道索引，不启动 FFmpeg
                          └── outputs：每个目标文件、每条轨道的动作；excluded：未选中的轨道
                                 │
                           run_plan：严格执行同一个 Plan
                                 │
                     分段或整片编码 → ffprobe 校验 → 防冲突发布 → 按授权回收原件 → 最终路径
```

| 边界 | 输入 → 输出 | 关键约束 |
|---|---|---|
| [媒体探测](<../format_core/probe.py>) | `probe(path, tools) → MediaInfo` | 读实际内容，不从扩展名猜。读取编码、语言、声道/采样率、分辨率、封面标志、时长和章节。匹配轨道使用 `ffprobe.stream.index` **绝对索引**；缺失或重复则拒绝，未知时长保留 `None`。 |
| [方案规划](<../format_core/planner.py>) | `make_plan(media, request, caps) → Plan` | 将容器/编码组合的保守规则与实际 muxer、encoder 能力取交集。任一阻塞项都会使整个计划 `outputs=()`；没有半份可执行计划。 |
| [转换执行](<../format_core/execute.py>) | `run_plan(plan, tools, out_dir, *, on_event, cancel, overwrite_source=False) → tuple[Path, ...]` | 只消费已检查的内部计划。按源轨显式 `-map`，按输出顺序显式指定编码器或 `copy`；从不因失败改用另一种编码。 |

[接口类型](<../format_core/model.py>)是调用约定。`indices=None` 表示全部相关轨道；空元组不是「全部」，会报错。显式选择保留探测顺序，不以勾选顺序重排。`Issue.index` 始终指输入轨道；`Event.output_index` 指本任务第几个输出文件，从 0 开始。不要把外部传来的命令或自行构造的 `Plan` 直接交给执行器。

### 用一部双语影片检验这套设计

假设 MKV 内有 `#0 H.264`、`#2 中文 AAC`、`#5 英语 AAC`、`#7 ASS 字幕`：

- 整片换成 MP4：返回 `COPY_UNVERIFIED`，定位 `#7`，**不产生文件**。明确选择 `(0, 2, 5)` 再规划，才会复制三轨并返回 `excluded=(7,)`。
- 只取英语：`Request('extract', indices=(5,))` 生成一个 M4A 输出，文件名带 `.a5`。执行参数的核心是 `-map 0:5 -c:0 copy -f ipod`；`0:5` 是输入绝对索引，并非「第六条音轨」。
- 要英语 MP3：`Request('extract', 'mp3', (5,))` 被拦；`Request('transcode', 'mp3', (5,))` 才可规划为 `encode / libmp3lame`。即使系统装有此编码器，提取模式也不会使用它。

无需安装 FFmpeg，即可在项目根目录用示例数据预览上述决策（不执行转换）：

```powershell
python -B -m examples.preview
```

<a name="接入代码"></a>

## 3. 接入代码

以下示例在**工作线程**中调用。`discover_tools()` 默认查 PATH；若应用自带工具，可传入同时包含 `ffmpeg.exe`、`ffprobe.exe` 的目录。更换工具构建后重新获取能力、重新规划。

```python
from pathlib import Path
from queue import SimpleQueue
from threading import Event
from format_core import CoreError, Request, capabilities, discover_tools, make_plan, probe, run_plan

tools = discover_tools()                   # 或 discover_tools(r"D:\FFmpeg\bin")
caps = capabilities(tools)                 # 同一套工具可在会话内复用
media = probe(Path(r"D:\素材\样片.mkv"), tools)
plan = make_plan(media, Request('extract'), caps)  # 无须猜测每一轨的目标扩展名

if not plan.ready:
    for issue in plan.issues:
        print(issue.index, issue.code, issue.message)
else:
    # 先把 plan.outputs[*].tracks 和 plan.excluded 交给调用方预览，再执行。
    events, cancel = SimpleQueue(), Event()
    try:
        files = run_plan(plan, tools, out_dir=r"D:\输出", on_event=events.put, cancel=cancel)
        print(files)                       # 不要根据输入名猜最终文件名
    except CoreError as err:
        print(err.code, str(err), err.detail, err.published)
```

探测和工具发现也可能抛 `CoreError`，调用方应在任务入口统一捕获。`run_plan` 是阻塞接口，但不要求任何特定事件循环。调用方持有取消标志，从另一线程 `cancel.set()`；事件监听器应快速返回，例如只把事件放入队列。多输入文件的排队、重试策略和任务历史由上层负责，不在内核里绑定界面状态。

<a name="命令行"></a>

### 3.1 命令行（UTF-8 JSON Lines）

在源码目录运行 `python -B -m format_core`。[模块启动器](<../format_core/__main__.py>)调用[命令行入口](<../format_core/cli.py>)，用于脚本化探测、预览和音视频转换。

```powershell
# 1) 校验工具目录与实际能力（--tools-dir 优先于 FORMAT_FACTORY_FFMPEG_DIR，最后查 PATH）
python -B -m format_core tools --tools-dir ".\tools\ffmpeg\bin"

# 2) 读取媒体与轨道（每行一条 UTF-8 JSON）
python -B -m format_core probe --tools-dir ".\tools\ffmpeg\bin" "D:\素材\样片.mkv"

# 3) 仅预览逐轨计划并拿到 plan_id（支持多个输入，--stream 可重复传绝对轨道索引）
python -B -m format_core plan --tools-dir ".\tools\ffmpeg\bin" --mode extract --stream 5 "D:\素材\样片.mkv"
# 视频转码可另加 --video-codec h264|hevc|av1|vp9；省略时使用所选封装的默认。
python -B -m format_core plan --mode transcode --target mp4 --video-codec hevc --video-acceleration auto "D:\素材\样片.mp4"
# 输出上限 20 MB，等比适配到 1280×720，24 fps
python -B -m format_core plan --mode transcode --target mp4 --video-acceleration auto --video-rate-mode size --video-target-bytes 20000000 --video-width 1280 --video-height 720 --video-fps 24 "D:\素材\样片.mp4"
# 可变码率 3500 kbps，画质优先
python -B -m format_core plan --mode transcode --target mp4 --video-rate-mode vbr --video-bitrate-kbps 3500 --video-preset quality "D:\素材\样片.mp4"
python -B -m format_core plan --mode transcode --target flac --audio-sample-rate 44000 "D:\素材\音乐.wav"
python -B -m format_core plan --mode transcode --target mp3 --audio-sample-rate 44100 --audio-bitrate-kbps 192 --audio-channels 1 "D:\素材\音乐.wav"

# 4) 按已确认的预览执行（单输入可用 --expect-plan 防止源或计划变化；多输入按顺序批处理）
python -B -m format_core run --tools-dir ".\tools\ffmpeg\bin" --mode extract --stream 5 --out-dir "D:\输出" --expect-plan "<64位plan_id>" "D:\素材\样片.mkv"
```

命令行视频转码默认采用智能控制体积。`--video-rate-mode` 支持 `smart`、`source`、`vbr`、`cbr`、`size`、`quality`。省略模式时单独提供 `--video-bitrate-kbps`、`--video-target-bytes` 或 `--video-quality` 分别选择 VBR、目标大小或恒定质量。`--video-preset` 可设 `fast`、`balanced` 或 `quality`。使用 Python 直接构造 `Request` 时，传入 `video_rate_mode="smart"` 即可启用智能控制。

使用智能分配时，在 `plan` 和 `run` 中都加上 `--video-acceleration cpu --video-cpu-auto`。手动指定 CPU 时可在 `plan` 和 `run` 中使用相同的 `--video-acceleration cpu --video-threads 8 --video-segments 4`。省略线程数时自动分配。省略段数时不启用手动并行，符合条件的长视频仍可按段保存断点。

命令行与 Python 接口省略视频加速参数时沿用 CPU 编码。可用 `--video-acceleration auto|cpu|nvenc|qsv|amf` 指定。若有硬件通过试编码，`tools` 输出中的 `hardware_encoders` 会列出它们。视频转码时调整音频须同时传 `--encode-audio`。命令行多输入按顺序执行。

- **输出协议（`v: 1`）：** `stdout` 始终只写逐行 UTF-8 JSON（绕过 Windows 重定向管道的默认代码页），实时刷新；`--help` 和参数错误只写 `stderr`。
  - `tools`：`{"v":1,"type":"tools","ffmpeg":...,"ffprobe":...,"muxers":[...],"encoders":[...]}`。
  - 文件命令（`probe`/`plan`/`run`）每行带 `v`、`type`、`input_index`（0 起）、`input`（原始入参）；`stamp.mtime_ns` 以十进制字符串输出，避免读取 JSON 时损失纳秒精度。
  - `probe` 输出 `media` 或 `error`；`plan` 输出 `plan`（含 `plan_id`、`ready`、`excluded`、`issues`、`outputs[].tracks[]`）或 `error`；`run` 依次输出 `plan`、`event*`、`result`（`ok`、`plan_id`、`published`、`error`）。
  - 批处理时单项失败或被拦截（`PLAN_BLOCKED` / `PLAN_CHANGED`）不会阻塞后续输入；只有收到中断信号才停止。
- **退出码与取消：** `0` 全部成功或帮助；`1` 存在失败、阻塞或管道断开；`2` 命令行参数错误；`130` 收到取消信号（支持 `SIGINT`、Windows `SIGBREAK` 和 `SIGTERM`），会终止并回收当前 FFmpeg 子进程，且保留之前已原子发布的文件路径在 `result.published` 中。

<a name="格式错误与输出边界"></a>

## 4. 格式、错误与输出边界

- **输入和输出不对称。** MP4/MKV/MOV/WebM 是首版视频目标；AVI/TS 等本地源文件可交给实际构建的解封装器探测。能读取某个容器，不代表它的每条轨道都能写进另一个容器。首版不接收 URL 或 UNC 输入。
- **兼容规则是保守清单，不是所有组合都支持。** 例如 WebM 放行 VP8/VP9/AV1 与 Vorbis/Opus；MP4 不把 ASS 当作可复制字幕。封面与主视频分开识别，未列入规则的附件、数据、字幕轨不会被静默丢弃。视频转码目前不会替用户转字幕。实际媒体的 profile、损坏数据等仍可能导致 FFmpeg 拒绝写入；此时返回失败，不降级。
- **音频输出按源编码推荐。** 除上述格式外，Vorbis 默认 Ogg，AC-3/E-AC-3/DTS 默认同编码的独立音频文件，受支持的 PCM 默认 WAV；已知兼容的音轨也可显式选 MKA。无默认方案返回 `NO_EXTRACTION_FORMAT`。音频转码预设为 MP3、M4A/AAC、FLAC、WAV/16-bit PCM；最后一种不能宣传为保留任意源位深。
- **进度与取消。** `started → progress* → published` 是单个输出的成功路径，失败/取消分别发 `failed`/`cancelled`。时长未知时 `fraction=None`，不伪造百分比。FFmpeg 停止后还要验证，只有发布时 `fraction=1`。取消在跑 FFmpeg 时会终止并回收进程；若正在复检，需等本次 ffprobe 返回或超时后才能结束。
- **发布粒度是一个文件。** 默认在源文件旁的“已转换”目录写出。先在目标目录的独立暂存区完成转换；核对非空、容器家族、章节数、轨道数/类型/编码、封面标志和复制音轨已知的采样率/声道数后才发布。MOV 家族生成的已知章节辅助轨单独处理。同名自动编号。只有主动选择「覆盖原文件」才会在发布后处理原件。多轨提取中途失败，已经成功发布的文件保留在 `CoreError.published`；未完成项不会作为成品交付。
- **校验的限度。** 换封装尽可能保留章节、标签和轨道标记，跨容器不承诺标签完全相同；只取音频不复制影片章节。ffprobe 有时只报告容器家族（如 MOV/MP4），因此还必须由规划器显式指定输出 muxer。日常结构校验不等于逐样本哈希验证。文件快照比较大小和修改时间，防止把旧计划用于通常的改写，不是密码学防篡改。

| 调用方拿到的代表性错误 | 应如何处理 |
|---|---|
| `TOOLS_MISSING` / `MISSING_MUXER` / `MISSING_ENCODER` | 检查配套工具或选择受支持方案；不要偷偷换预设。 |
| `NO_AUDIO` / `UNKNOWN_INDEX` / `COPY_UNVERIFIED` | 向用户指出对应的轨道或未确认的容器组合；更改请求后重新规划。 |
| `TRANSCODE_REQUIRED` | 如 AAC → MP3，不是工具缺失，而是目标必须重新编码；可改选 M4A 保留原轨，不能自动同意转码。 |
| `VIDEO_SIZE_TOO_SMALL` / `SIZE_TARGET_UNREACHABLE` | 规划时预算过低，或完整转码后仍超出指定上限。提高目标大小或减少音轨后重新预览。 |
| `OVERWRITE_UNSAFE` / `RESUME_BUSY` | 关闭不适用的覆盖选项，或等其他正在使用同一断点的任务结束。 |
| `PLAN_BLOCKED` / `PLAN_CHANGED` | 计划未就绪，或文件/能力变化导致与预览 `plan_id` 不一致；不启动 FFmpeg，需重新预览确认。 |
| `PROBE_FAILED` / `PROBE_TIMEOUT` / `SOURCE_CHANGED` | 检查输入或重新探测，不执行旧计划。 |
| `FFMPEG_FAILED` / `VERIFY_FAILED` / `IO_FAILED` | 查看限长诊断或磁盘状态；修复后再重试。 |
| `CANCELLED` | 告知已取消，并以 `published` 中的路径报告之前已完成的输出。 |

<a name="验收与交接"></a>

## 5. 验收与交接

测试与桌面应用共用[依赖清单](<../requirements-desktop.txt>)。在项目根目录执行下列命令，真实媒体验收还需要 FFmpeg 和 ffprobe。

```powershell
python -m pip install -r requirements-desktop.txt
# 若工具已在 PATH 中，省略下一行。否则改成本机实际路径。
$env:FORMAT_FACTORY_FFMPEG_DIR = '.\tools\ffmpeg\bin'
python -B -m unittest discover -s tests -v
```

- **离线契约测试（无需 FFmpeg）：**[解析测试](<../tests/test_probe.py>)、[规划测试](<../tests/test_planner.py>)、[执行器测试](<../tests/test_execute.py>)、[CLI 测试](<../tests/test_cli.py>)。覆盖绝对索引、无音轨、未知时长、封面与字幕、编码器缺失、中文路径、冲突文件、取消、批处理隔离与失败后不发布等。
- **真实媒体验收（需配套 FFmpeg/ffprobe）：**
  - [基础真实媒体验收](<../tests/test_media_integration.py>)：① H.264 + AAC 的 MP4 → MKV → MP4 全程复制且源文件哈希不变；② 从两个不同频率的 FLAC 音轨中选指定语言，比较提取前后的解码 PCM 样本数和 SHA-256；③ AAC 原样提取成 MP3 被拒，明确转码后得到 MP3。
  - [多轨与 CLI 真实回归](<../tests/test_real_tracks.py>)：① 含前置字幕的双语 AAC MKV 按绝对索引提取第二音轨为 M4A，逐包核对压缩音频包 SHA-256 序列完全一致；② 含 ASS 字幕的 MKV 转 MP4 精准拦截字幕索引，显式排除后成功换封装；③ H.264 + AAC 转 WebM 默认拦截，显式开启音频转码后输出 VP9 + Opus；④ 带章节 MKV → MP4 保留章节；⑤ 带 MJPEG 封面的 MP4 换封装及视频转码保留封面标志；⑥ WebM 中 Opus 原样提取为 `.opus` 并逐包核对哈希，以及音频转码 FLAC/WAV 预设；⑦ `python -m format_core` 完整 `tools → probe → plan → run --expect-plan → PLAN_CHANGED → 批处理` 子进程联测。
- **工作台测试**　[进程内任务测试](<../tests/test_workbench.py>)覆盖自定义工具确认、计划指纹、取消、事件增量读取和资源管理器定位约束。[控制器测试](<../tests/test_desktop_controller.py>)检查队列状态和恢复记录。
- **桌面验收**　在 Windows、Python 3.13.11 和 FFmpeg 9.0.2 下，475 项自动化测试通过，桌面验收范围见[发布核对记录](release-171.md)。验证项目包括[队列恢复](<../tests/test_session.py>)、[实际中断与重启](<../tests/ui_session_smoke.py>)、[主题色切换](<../tests/ui_accents_smoke.py>)、[程序异常](<../tests/test_diagnostics.py>)、[引擎故障提示](<../tests/test_failure_hints.py>)、[正式版入口](<../tests/ui_release_smoke.py>)、[断点清理](<../tests/test_resume_cleanup.py>)、[语言切换](<../tests/ui_language_smoke.py>)、[千项队列](<../tests/ui_bulk_smoke.py>)、[资源设置](<../tests/ui_resources_smoke.py>)、[桌面端实测](<../tests/ui_native_smoke.py>)、[音频与硬件加速实测](<../tests/ui_tuning_smoke.py>)、[视频参数测试](<../tests/ui_video_options.py>)、[快速切换测试](<../tests/ui_motion_smoke.py>)、[续转测试](<../tests/ui_resume_smoke.py>)、[原文件夹输出测试](<../tests/ui_source_folder_smoke.py>)和[便携版验收](<../scripts/test-native-package.ps1>)。桌面端实测中，从双语样片提取第二音轨后，21,600 个解码 PCM 样本与原音轨完全一致。详见[复测方法](<desktop-performance.md>)。
- 缺少工具或样片编码器时真实媒体用例会标为 **skipped**，不算通过。新增格式时，先加源/目标样例与拒绝用例，再扩展兼容表，最后用真实文件验收；不要只加一个扩展名。

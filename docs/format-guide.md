# Windows 格式工厂：格式分类与扩展路线

这份目录面向**日常桌面转换、媒体制作与常见专业交换**。它不是全球所有后缀的名单，也不是产品支持声明。完整的[可筛选 CSV](<format-catalog.csv>)按格式或编码家族列出常见后缀、类型、特性、开发优先级、可选本地引擎、转换边界和来源。别名合并，不把同一格式的每种拼写都计成新格式。

## 1. 用户看到的分类

| 工作区 | 子类和典型格式 | 需要独立处理的情况 |
|---|---|---|
| **视频** | **容器**：MP4、MKV、MOV、WebM、AVI、FLV、WMV/ASF、3GP、TS/M2TS、VOB、OGV、MXF、GXF。**编码**：H.264、HEVC、VP8/VP9、AV1、VVC、MPEG-2、ProRes、DNxHD/HR、FFV1、DV。 | 容器是输出格式，编码是轨道设置。DVD 标题或 IMF 工程由多个文件组成，不等于一个 VOB/MXF。 |
| **音频** | **编码或采样**：PCM、FLAC、ALAC、APE、TTA、TAK、WavPack、MP3、AAC、Opus、Vorbis、WMA、AC-3、E-AC-3、DTS、TrueHD、AMR。**容器**：WAV、AIFF、M4A、MKA、Ogg、CAF、AU、DSF/DFF。 | MIDI 是乐器事件，转 WAV 需要音色库和合成器。DSD 转 PCM 属于信号变换，不是原样提取。 |
| **图片** | JPEG/JFIF、PNG、WebP、AVIF、HEIC/HEIF、BMP、TIFF、JPEG 2000、JPEG XL、QOI、ICO/CUR；RAW 另按 DNG、CR2/CR3、NEF、ARW、RAF、ORF、RW2 等分。 | 区分 Alpha、ICC、位深、HDR、EXIF 方向、多页和 RAW 显影，不能一律扁平化。 |
| **动图** | GIF、APNG，以及 WebP、AVIF 的动画变体。 | 若输出只支持静态，需让用户选帧；转 GIF 要提示调色板量化和透明度变化。 |
| **矢量与设计** | SVG、EPS、AI、CDR；PSD/PSB、XCF、ORA 等分层工程。 | 位图转 SVG 是描摹或把位图嵌进 SVG，两者都不等于找回原始矢量；PSD→PNG 多为合成图导出。 |
| **字幕与歌词** | SRT、ASS/SSA、WebVTT、TTML、LRC；图形字幕 PGS、VobSub；内嵌字幕 `mov_text` 等。 | ASS→SRT 会丢样式；PGS→SRT 是 OCR，不是字符编码转换。外挂字幕、容器嵌入、压入画面是三个操作。 |
| **流媒体与清单** | HLS（`.m3u8` + TS/fMP4 等）、DASH（`.mpd` + 分片）、M3U、CUE。 | 清单只有引用；默认不跟随外部文件或链接，不做下载、DRM 处理或自动扫描目录。 |
| **文档与 PDF / 电子书** | DOC/DOCX、ODT、RTF、PPT/PPTX、ODP、PDF、XPS；EPUB、MOBI、AZW3、FB2、CBZ/CBR。 | Office→PDF 是固定版式导出；扫描 PDF→文字需 OCR；PDF→DOCX 需要版面重建，不保证恢复原结构。 |
| **表格与数据 / 文本与交换** | XLS/XLSX、ODS、CSV/TSV、JSON/JSONL、XML、YAML、Parquet、Arrow、SQLite 等。 | CSV 没有多工作表、样式或公式语义；需明确选择表、类型、字符编码、分隔符；数据库要保留或显式舍去约束。 |
| **压缩与归档 / 光盘与虚拟磁盘** | ZIP、7z、RAR、TAR、GZIP/BZIP2/XZ/Zstd；ISO、IMG、VHD/VHDX、VMDK、QCOW2。 | RAR 可做解包输入，不等于可创建 RAR；TAR 是归档，GZIP 是压缩。磁盘镜像是独立工具，不按普通压缩包默认挂载或执行。 |
| **专业资产** | 字体 TTF/OTF/WOFF/WOFF2，三维 GLB/glTF、OBJ、FBX、USD、STL、3MF，CAD STEP/DXF/DWG，GIS GeoTIFF、GeoJSON、GPKG、SHP、点云 LAS/LAZ，科学/医疗 DICOM、FITS、NIfTI。 | 三维材质和动画、CAD 几何精度、GIS 坐标参考系、医学数据位深和隐私是各自的验收项，不能套用通用媒体转换。 |
| **邮件与日历** | EML、MSG、MBOX、PST、ICS、VCF。 | 附件、时区、重复规则和隐私信息需单独处理。 |

## 2. 容易误解的地方

1. **WAV 不是「CD 音质」的同义词。** WAV/AIFF/CAF/MKA 是容器或封装家族，内部可能存不同的音频编码。典型 CD 音频是 44.1 kHz、16-bit、双声道的 PCM。FLAC 是 PCM 的无损压缩，压缩率随内容变化，不固定是 2:1。把 MP3 变成 FLAC 不会找回此前丢失的信号；浮点或 DSD 转整数 PCM 也不能按「原样」宣传。参见 [FLAC RFC 9639](https://www.rfc-editor.org/rfc/rfc9639.html) 和 [美国国会图书馆的音频资料](https://www.loc.gov/preservation/digital/formats/fdd/sound_fdd.shtml)。
2. **MPC 是有损的；WMA、DTS 的家族名都不能判定所有变体。** 参见 [Musepack 官方说明](https://www.musepack.net/) 和 [Matroska 编码映射](https://www.matroska.org/technical/codec_specs.html)。例如传统 DTS Core 有损，DTS-HD Master Audio 有无损扩展；WavPack 混合模式要有对应纠错数据才可无损还原。`.m4a` 里的 AAC 和 ALAC 完全不同。
3. **MP4/MKV 与 H.264/AV1 不处在同一层。** MKV 内的 H.264+AAC 可以视实际音轨与目标规则换封装为 MP4；ASS 字幕或不兼容轨不得自动删掉。将 AAC 原样提取为 M4A 不需重新压缩；要求 MP3 则必须转码。HLS 可用 TS，也可用 fMP4 等分段；HLS/DASH 不是普通单文件格式。参见 [FFmpeg 格式说明](https://ffmpeg.org/ffmpeg-formats.html)、[FFmpeg 编解码器说明](https://ffmpeg.org/ffmpeg-codecs.html)及 [HLS RFC 8216](https://www.rfc-editor.org/rfc/rfc8216.html#section-3)。
4. **图片输出无损压缩，不代表整个转换链保真。** 透明 PNG→JPEG，必须显式选择压平背景颜色；把 HDR 图片缩成 8-bit 常规 PNG、RAW 显影成 RGB、把多页 TIFF 只导出第一页，都可能丢掉其他信息。HEIF 是容器家族，HEIC 通常指其中的 HEVC 图像；AVIF 使用 AV1。TIFF 的具体压缩可有损或无损，不能仅凭后缀判定。参见 [MDN 图像格式指南](https://developer.mozilla.org/zh-CN/docs/Web/Media/Guides/Formats/Image_types) 和 [libvips 格式概览](https://www.libvips.org/)。

## 3. 当前产品与建议排期

Windows 桌面工作台在本机处理音视频、图片和文档。[导入规则](<../format_core/workbench.py>)检查路径与后缀，随后由[音视频规划器](<../format_core/planner.py>)、[图片引擎](<../format_core/image_core.py>)或[文档引擎](<../format_core/doc_core.py>)确认可用的转换路径。

| 当前动作 | 逻辑输出目标 | 边界 |
|---|---|---|
| 换封装／视频转码 | `.mp4`、`.mkv`、`.mov`、`.webm` | 换封装逐轨检查；MP4/MKV 可选 H.264、HEVC、AV1、VP9；MOV 可选 H.264、HEVC；WebM 可选 AV1、VP9。音频是否重新编码由用户显式确认。 |
| 原样提取音轨 | `.m4a`、`.mp3`、`.flac`、`.opus`、`.ogg`、`.wav`、`.mka`、`.ac3`、`.eac3`、`.dts` | 必须匹配原音频编码、复用器和产品规则；无兼容组合就阻止，不偷转码。 |
| 音频转码 | `.m4a`（AAC）、`.mp3`、`.flac`、`.wav`（16-bit PCM） | 采样率、标签和元数据可能发生变化。 |
| 视频转动图 | `.gif`、`.apng` | 从视频轨生成动图，不保留音频。 |
| 静态图片 | `.jpg`、`.png`、`.webp`、`.bmp`、`.pdf` | HEIC、HEIF 输入需要可用的解码器。动画图片导出静帧。 |
| 文档与表格 | PDF 转 PNG 或 JPG，DOCX 转 TXT 或 MD，XLSX 与 CSV 互转 | PDF 按页导出图片。XLSX 只导出活动工作表。DOC、DOCX、ODT、RTF 转其他办公格式或 PDF 需安装 LibreOffice。 |

本机 FFmpeg 9.0.2 枚举到 184 个封装器名和 221 个编码器名。应用可用的音视频格式还受规划规则、轨道兼容性和实际硬件试编码结果限制。CSV 的「输入准入」和「输出模式」反映音视频与图片的导入和规划规则，文档转换以工作台预览为准。内嵌轨支持是另外一层，例如 MKV 中可复制的 SRT 轨不等于能输入、输出独立 `.srt` 文件。

- **P0：现有基线。** 保持换封装、音频原样提取和明确转码的逐轨预览。不能自动降级编码，也不能默认丢字幕、附图或章节。
- **P1 候选**　视频抽帧、SRT/ASS/WebVTT 字幕导出、ALAC 重新编码和更多 PCM 位深。新增预设前先用真实 Windows 样片验收。
- **P2 候选**　扩展文档与表格转换、PDF 文字识别、常见电子书和归档。候选工具包括 [Pandoc](https://pandoc.org/MANUAL.html)、[calibre](https://manual.calibre-ebook.com/generated/en/ebook-convert.html) 和 [7-Zip](https://www.7-zip.org/)。[LibreOffice](https://help.libreoffice.org/latest/en-US/text/shared/guide/convertfilters.html) 的新增转换路径也需逐项验证。
- **P3 / R：按需加入 / 仅识别。** RAW、复杂矢量、专业视频、CAD/3D、GIS、医疗和磁盘镜像需要各自的引擎及验证；脚本项目、流媒体清单、受保护内容不要自动执行或引入通用互转入口。

## 4. 怎样维护目录而不把它误当作转换矩阵

- **分类目录**记录人能看到的名字、别名、类别与风险。后缀可以重名：`.sub` 可能是 MicroDVD 文字，也可能是 VobSub 位图；`.ts` 可是传输流或 TypeScript 源码，`.mpp` 可是 Project 或 Musepack。用文件签名、容器探测、必要的伴随文件和用户选择判别，不能按字母直接执行。可参考 [PRONOM 格式签名库](https://pronom.nationalarchives.gov.uk/about)。
- **转换矩阵**另行记录方向与前提：`源容器 + 源轨道编码 + 动作 → 目标容器 + 目标编码`，非媒体还要明确页、帧、工作表、色彩或结构策略。每条路径分别记录读取与写出是否已测，并标出原样复制、重新编码或可能丢失的信息；不写成“支持任意 A⇄B”。
- **上线门槛**：音轨原样复制用编码包或解码样本校验；图片验证 Alpha/ICC/位深/帧页；字幕对齐时间戳和文本；Office/PDF 比较页数、字体、表格和文字；归档防止路径越界和异常解压尺寸。只处理用户选定的本地文件，先写暂存，验证后发布。默认保留源文件。用户明确勾选并确认覆盖后，按[原件保护规则](<../format_core/output.py>)执行。
- **引用与覆盖范围**：[Library of Congress 数字格式分类](https://www.loc.gov/preservation/digital/formats/fdd/descriptions.shtml)用于建立专业类目，[IANA Media Types](https://www.iana.org/assignments/media-types)用于核对标准网络类型，IANA 名称不是扩展名表；厂商/项目文档用于核对具体变体。CSV 每行含参考链接，产品支持由代码而非来源表决定。

供维护者：在项目根目录用 `python -B -m tools.build_format_catalog` 生成 UTF-8 带 BOM 的 CSV（依赖已安装的桌面组件），`python -B -m tools.build_format_catalog --check` 检查导出与目录定义是否一致。

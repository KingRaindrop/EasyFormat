"""Actionable desktop diagnostics derived from engine status and known error signatures."""
from __future__ import annotations

import re

from .i18n import tr


_PROCESS_ERRORS = {"FFMPEG_FAILED", "PROBE_FAILED", "CAPABILITIES_FAILED", "VERIFY_FAILED", "DOC_FAILED"}
_IO_ERRORS = _PROCESS_ERRORS | {"IO_FAILED", "TOOL_START_FAILED", "IMAGE_FAILED", "INVALID_INPUT", "INVALID_PATH"}
# Only classify Windows statuses we recognize. FFmpeg also returns negative
# AVERROR values, which are ordinary conversion failures, not Windows crashes.
_FAULTS = {
    0xC0000005: "无效内存访问",
    0xC00000FD: "线程栈溢出",
    0xC0000374: "堆内存损坏",
    0xC0000409: "触发快速失败保护，可能与系统安全检查有关",
}
_LOAD_FAILURES = {0xC000007B, 0xC0000135, 0xC0000139, 0xC0000142}
_BY_CODE = {
    "TOOLS_MISSING": "可重新运行安装程序并勾选 FFmpeg，或在设置中选择同时包含 ffmpeg.exe 和 ffprobe.exe 的目录。",
    "ENGINE_MISSING": "请安装 LibreOffice，或选择无需该引擎的输出格式。",
    "PROBE_TIMEOUT": "读取源文件用时过长。请先将文件复制到本机磁盘，确认能正常打开后再重试。",
    "CAPABILITIES_TIMEOUT": "FFmpeg 未及时响应。请关闭占用资源较多的任务后重新探测，或改用随附的工具。",
    "GPU_VERIFY_FAILED": "硬件处理后的画面未通过校验。请切换至 CPU 软件编码后重试。",
    "INTERNAL_ERROR": "请单独重试此文件。若仍失败，请记录源格式、目标格式和转换设置，便于排查。",
}


def _process_hint(error: dict) -> str:
    status = error.get("returncode")
    if type(status) is not int or not -(1 << 31) <= status < (1 << 32):
        return ""
    # Windows exit codes may be represented as signed or unsigned 32-bit integers.
    status &= 0xFFFFFFFF
    value = f"0x{status:08X}"
    if status in _FAULTS:
        cause = tr(_FAULTS[status])
        if error["code"] == "FFMPEG_FAILED":
            return tr("FFmpeg 异常退出（{cause}，{status}），本次转换中断。若正在使用硬件加速，请改用 CPU 软件编码。若仍失败，请更新 FFmpeg 并单独重试此文件。",
                      cause=cause, status=value)
        if error["code"] == "DOC_FAILED":
            return tr("LibreOffice 异常退出（{cause}，{status}），文档转换中断。请确认文档能在 LibreOffice 中打开，必要时修复或更新 LibreOffice。",
                      cause=cause, status=value)
        return tr("检测工具异常退出（{cause}，{status}），本次检测中断。请重新探测工具，并用其他文件检查问题是否只出现在此文件上。",
                  cause=cause, status=value)
    if status in _LOAD_FAILURES:
        return tr("Windows 无法加载引擎或其依赖项（{status}）。请修复安装，或换用与系统匹配的完整工具包。", status=value)
    if status == 0xC000001D:
        return tr("引擎报告非法指令（{status}）。请检查当前 CPU 是否支持该工具版本，或换用兼容版本。", status=value)
    if status == 0xC0000017:
        return tr("引擎无法分配内存（{status}）。请减少并发任务，关闭占用内存较多的程序后重试。", status=value)
    return ""


def failure_hint(error: dict) -> str:
    """Return a localized suggestion only when the original diagnostic supports it."""
    if not error:
        return ""
    code = error.get("code")
    if code in _BY_CODE:
        return tr(_BY_CODE[code])
    if code not in _IO_ERRORS:
        return ""
    if code in _PROCESS_ERRORS:
        hint = _process_hint(error)
        if hint:
            return hint
    detail = (error.get("detail") or "").casefold()
    # Match system exceptions at the start, not numbers or keywords in user paths.
    match = re.match(r"^\[(?:winerror|errno) (\d{1,5})\]", detail)
    system = match[0] if match else ""
    # Keep adjacent error text but don't match a Windows filename as a diagnosis.
    detail = re.sub(r"[a-z]:[\\/][^:\r\n]*", "", detail)
    if system in ("[winerror 112]", "[winerror 39]", "[errno 28]") or "no space left on device" in detail:
        return tr("磁盘剩余空间不足。请检查输出目录和临时目录所在的磁盘，释放空间或更换输出目录。")
    if system in ("[winerror 32]", "[winerror 33]") or "being used by another process" in detail:
        return tr("文件可能正被其他程序占用。请关闭正在使用该文件的播放器或编辑器后重试。")
    if system in ("[winerror 5]", "[errno 13]") or "permission denied" in detail or "access is denied" in detail:
        return tr("访问被拒绝。请检查文件和工具的访问权限，并选择有写入权限的输出目录。")
    if system in ("[winerror 193]", "[winerror 216]", "[winerror 126]", "[winerror 127]"):
        return tr("工具的版本或依赖项可能与系统不匹配。请检查可执行文件并修复安装。")
    if code not in _PROCESS_ERRORS:
        return ""
    if "moov atom not found" in detail:
        return tr("缺少视频索引。请确认录制或下载已完成，必要时从原始来源重新获取文件。")
    if "invalid data found when processing input" in detail:
        return tr("引擎无法识别输入数据。请检查源文件是否完整、能否正常播放，以及引擎是否支持该格式。")
    if code != "FFMPEG_FAILED":
        return ""
    if any(token in detail for token in (
        "cannot load nvcuda.dll", "cannot load nvencodeapi64.dll", "no capable devices found",
        "openencodesessionex failed", "driver does not support the required nvenc api",
        "error creating a mfx session", "error initializing an mfx session", "amfrt64.dll failed to open",
        "cuda_error_no_device", "cuda_error_out_of_memory", "no device available for decoder",
    )):
        return tr("硬件加速不可用或资源不足。请切换至 CPU 软件编码，或检查显卡驱动并减少 GPU 并发任务。")
    if any(token in detail for token in ("unknown encoder", "unknown decoder", "no such filter")):
        return tr("当前 FFmpeg 缺少所需的编解码器或滤镜。请在设置中重新探测能力，或换用支持该功能的版本。")
    if "cannot allocate memory" in detail or "out of memory" in detail:
        return tr("可用内存可能不足。请减少并发转换数量或分段数后重试。")
    return ""

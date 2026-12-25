"""Headless FFmpeg conversion core. No third-party Python dependency or UI event loop."""
from .execute import build_argv, run_plan
from .model import Capabilities, CoreError, Event, MediaInfo, Plan, Request, Tools
from .planner import make_plan
from .probe import capabilities, discover_tools, probe

__all__ = [
    "Capabilities", "CoreError", "Event", "MediaInfo", "Plan", "Request", "Tools",
    "build_argv", "capabilities", "discover_tools", "make_plan", "probe", "run_plan",
]

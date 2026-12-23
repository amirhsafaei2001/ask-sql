from .frame import Kind, column_kinds, to_frame
from .insights import Analysis, Insight, analyze
from .presets import PRESETS, Preset, available_presets

__all__ = [
    "PRESETS",
    "Analysis",
    "Insight",
    "Kind",
    "Preset",
    "analyze",
    "available_presets",
    "column_kinds",
    "to_frame",
]

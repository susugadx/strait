"""同じ仕事に属する観測を分析する独立した Python パッケージ。"""

from .classification import Features, LabeledExample, classify
from .forecast import evaluate, forecast
from .indicators import compare_demand, detect_anomaly, estimate_search_traffic, summarize
from .observations import Evidence, Observation, Period, Scope, Series, Snapshot

__all__ = [
    "Evidence",
    "Features",
    "LabeledExample",
    "Observation",
    "Period",
    "Scope",
    "Series",
    "Snapshot",
    "classify",
    "compare_demand",
    "detect_anomaly",
    "estimate_search_traffic",
    "evaluate",
    "forecast",
    "summarize",
]

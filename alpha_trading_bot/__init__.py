"""
Alpha Trading Bot - 精简版
"""

from .config.models import (
    Config,
    ExchangeConfig,
    TradingConfig,
    AIConfig,
    StopLossConfig,
)
from .core.bot import TradingBot, main

# 版本号：与 pyproject.toml [project].version 保持一致（pyproject 为唯一
# 事实来源，AQ-013C；一致性由 tests/unit/test_startup.py 单测锁定）。
__version__ = "4.0.0"
__all__ = [
    "Config",
    "ExchangeConfig",
    "TradingConfig",
    "AIConfig",
    "StopLossConfig",
    "TradingBot",
    "main",
]

"""AQ-017 B: prompt 趋势阶段判别段落 (env 开关默认关闭)。

锁定要求:
- PROMPT_PHASE_AWARE_ENABLED 关闭 (默认) 时 build_prompt 输出与现版
  逐字节一致 (同一输入快照 sha256 对比, 摘要采集自 v4.2.0 基线)。
- 开启时输出含阶段判别段落、峰值位置/回调深度/HTF 字段, 且段落内
  不含任何置信度抬升引导关键词 (策略报告: 抬带=重新纳入亏损样本)。
- market_data 缺阶段字段时子项整行省略, 不填默认值误导模型。
"""

import hashlib
import importlib
from typing import Any, Dict

import pytest

from alpha_trading_bot.ai import prompt_builder as pb_module
from alpha_trading_bot.ai.prompt_builder import build_prompt
from alpha_trading_bot.config import thresholds as thresholds_module

# v4.2.0 基线 (be2609e) 快照摘要: 开关关闭时 build_prompt 必须逐字节复现
BASELINE_DIGESTS = {
    "default": "fd824302659f621c59b58cefef45c4f41e3814a732a8bb964d101c4cb2f31ea5",
    "kimi": "8e903331b35870204cf2a00a6f46b10998064bea6efaac9e783c8b8e25f4fa06",
    "deepseek": "97963fec5711954a4dbf5cff1a138d295b5573c32a8c7a85cc6bcb9fa84331a0",
}

PHASE_HEADER = "【趋势阶段判别】"

# 置信度抬升引导关键词 (策略报告修正点: 明确禁止, 段落内一律不得出现)
FORBIDDEN_BOOST_KEYWORDS = [
    "提高置信度",
    "提升置信度",
    "上调置信度",
    "抬升置信度",
    "放宽",
    "降低标准",
    "放松标准",
    "降低门槛",
]


def _snapshot_market_data(**overrides: Any) -> Dict[str, Any]:
    """基线摘要采集所用的固定输入快照 (与 BASELINE_DIGESTS 一一对应)。"""
    data: Dict[str, Any] = {
        "price": 64000.0,
        "high": 64800.0,
        "low": 63200.0,
        "change_percent": 1.85,
        "recent_15m_summary": {
            "low_24h_15m": 63210.0,
            "high_24h_15m": 64800.0,
            "position_pct": 78.0,
            "change_4h_pct": 0.92,
        },
        "market_structure": "bullish",
        "market_structure_direction": "long",
        "market_structure_htf": "bullish",
        "risk_reward_ratio": 2.4,
        "long_risk_reward_ratio": 2.1,
        "short_risk_reward_ratio": 0.8,
        "nearest_support": 63200.0,
        "nearest_resistance": 64800.0,
        "position_size_factor": 1.0,
        "technical": {
            "rsi": 58.0,
            "macd": 12.0,
            "macd_histogram": 0.02,
            "adx": 28.0,
            "atr_percent": 0.004,
            "bb_position": 0.62,
            "trend_direction": "up",
            "trend_strength": 0.24,
        },
        "price_history": [63500.0 + i * 40 for i in range(24)],
    }
    data.update(overrides)
    return data


def _phase_block(prompt: str) -> str:
    """截取阶段判别段落 (从段首到 prompt 末尾)。"""
    idx = prompt.index(PHASE_HEADER)
    return prompt[idx:]


@pytest.fixture
def phase_flag(monkeypatch: pytest.MonkeyPatch):
    """开关夹具: 默认关闭 (与生产一致), 用例内显式开启。"""

    def _set(enabled: bool) -> None:
        monkeypatch.setattr(pb_module, "PROMPT_PHASE_AWARE_ENABLED", enabled)

    _set(False)
    return _set


class TestSwitchOffIsolation:
    """开关关闭 (默认): 输出与现版逐字节一致。"""

    def test_default_flag_is_disabled(self) -> None:
        assert thresholds_module.PROMPT_PHASE_AWARE_ENABLED is False

    def test_env_default_disabled_on_reload(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("PROMPT_PHASE_AWARE_ENABLED", raising=False)
        importlib.reload(thresholds_module)
        assert thresholds_module.PROMPT_PHASE_AWARE_ENABLED is False

    @pytest.mark.parametrize("provider", ["default", "kimi", "deepseek"])
    def test_output_byte_identical_to_baseline(
        self, phase_flag: Any, provider: str
    ) -> None:
        phase_flag(False)
        prompt = build_prompt(_snapshot_market_data(), provider=provider)
        digest = hashlib.sha256(prompt.encode()).hexdigest()
        assert digest == BASELINE_DIGESTS[provider]

    def test_no_phase_section_when_off(self, phase_flag: Any) -> None:
        phase_flag(False)
        prompt = build_prompt(_snapshot_market_data(), provider="default")
        assert PHASE_HEADER not in prompt


class TestSwitchOnContent:
    """开关开启: 含阶段判别段落与既有字段, 无置信度抬升引导。"""

    def test_contains_phase_section_and_data_fields(self, phase_flag: Any) -> None:
        phase_flag(True)
        prompt = build_prompt(_snapshot_market_data(), provider="default")
        block = _phase_block(prompt)

        assert PHASE_HEADER in block
        # 距 24h 高点位置 + 回调深度
        assert "距24h高点位置" in block
        assert "自24h高点回调深度" in block
        assert "-1.23%" in block  # (64000-64800)/64800
        # 日内峰值区间位置 (15m 粒度摘要)
        assert "15m粒度24h区间位置" in block
        assert "近24h(15m粒度) 峰值" in block
        # HTF 共振信息
        assert "HTF共振信息" in block
        assert "4h结构: bullish" in block
        assert "24h涨跌幅: +1.85%" in block
        assert "当前1h趋势: up" in block
        # 阶段判别要求: 延伸段低置信/HOLD + 主升段回调可高置信
        assert "峰值后延伸段" in block
        assert "主动给出低置信度" in block
        assert "HOLD" in block
        assert "主升段回调" in block

    def test_phase_block_has_no_confidence_boost_guidance(
        self, phase_flag: Any
    ) -> None:
        phase_flag(True)
        prompt = build_prompt(_snapshot_market_data(), provider="default")
        block = _phase_block(prompt)
        for keyword in FORBIDDEN_BOOST_KEYWORDS:
            assert keyword not in block, f"段落含抬升引导关键词: {keyword}"

    def test_jev_context_still_appended_after_phase_block(
        self, phase_flag: Any
    ) -> None:
        phase_flag(True)
        prompt = build_prompt(
            _snapshot_market_data(), provider="default", jev_context="JEV初读"
        )
        assert "快速模型初读" in prompt
        assert prompt.index(PHASE_HEADER) < prompt.index("快速模型初读")


class TestMissingFieldDegradation:
    """market_data 缺阶段字段: 子项整行省略, 不填默认值误导模型。"""

    def test_missing_phase_fields_omit_subitems(self, phase_flag: Any) -> None:
        phase_flag(True)
        # 无 high / recent_15m_summary / htf / change_percent / trend 字段
        prompt = build_prompt({"price": 64000.0}, provider="default")
        block = _phase_block(prompt)

        assert PHASE_HEADER in block
        assert "距24h高点位置" not in block
        assert "自24h高点回调深度" not in block
        assert "15m粒度24h区间位置" not in block
        assert "HTF共振信息" not in block
        assert "阶段数据不足" in block
        # 判别要求仍保留 (措辞不依赖缺失数据)
        assert "峰值后延伸段" in block
        assert "主升段回调" in block

    def test_partial_fields_keep_available_subitems(self, phase_flag: Any) -> None:
        phase_flag(True)
        prompt = build_prompt(
            {
                "price": 64000.0,
                "high": 64800.0,
                "market_structure_htf": "bearish",
            },
            provider="default",
        )
        block = _phase_block(prompt)
        assert "距24h高点位置" in block
        assert "自24h高点回调深度" in block
        assert "HTF共振信息" in block
        assert "4h结构: bearish" in block
        # 缺失的 15m 摘要子项省略, 不出现默认值
        assert "15m粒度24h区间位置" not in block
        assert "当前1h趋势" not in block

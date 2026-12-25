"""
AI客户端 - 支持单AI/多AI融合

功能增强：
- 指数退避重试机制
- 信号分布统计监控
- 动态阈值可视化
- 备用提供商自动切换
- 信号优化集成 (AISignalIntegrator)
- 信号缓存机制
"""

import asyncio
import copy
import hashlib
import importlib
import logging
import math
import os
import re
import time
from collections import defaultdict
from typing import Any, Dict, Optional, Tuple

from alpha_trading_bot.config.models import AIConfig, resolve_provider
from alpha_trading_bot.utils.observability import (
    record_fallback_invocation,
    record_gemini_request,
)

from .integrator import AISignalIntegrator
from .integrator_config import IntegrationConfig
from .jev.fast_lane import JevFastLane
from .prompt_builder import build_prompt
from .providers import get_provider_config
from .response_parser import extract_decision_details, parse_response

logger = logging.getLogger(__name__)


SENSITIVE_PATTERNS = [
    re.compile(r"(bearer\s+)[a-z0-9._\-]+", re.IGNORECASE),
    re.compile(r"(api[_-]?key\s*[:=]\s*)[a-z0-9._\-]+", re.IGNORECASE),
    re.compile(r"(google[_-]?api[_-]?key\s*[:=]\s*)[a-z0-9._\-]+", re.IGNORECASE),
    re.compile(r"(gemini[_-]?api[_-]?key\s*[:=]\s*)[a-z0-9._\-]+", re.IGNORECASE),
]


def _redact_sensitive_text(text: str, max_length: int = 240) -> str:
    """对错误文本做脱敏并限制长度，避免日志泄露敏感信息。"""
    sanitized = text
    for pattern in SENSITIVE_PATTERNS:
        sanitized = pattern.sub(r"\1[REDACTED]", sanitized)
    if len(sanitized) > max_length:
        sanitized = sanitized[:max_length] + "..."
    return sanitized


def format_decision_details(details: Dict[str, Any]) -> str:
    """格式化 LLM 决策细节为单行日志（2026-12-21 建议 1: 信号可观测性）。

    背景: 12-14~12-21 归因发现 qwen 1066/1067 次 hold 但 reason/hold_reason
    全部被丢弃, 无法定位模型观望的具体理由。空 details → 空串(不打日志)。
    """
    if not details:
        return ""
    parts = []
    if details.get("reason"):
        parts.append(f"reason={details['reason']}")
    if details.get("hold_reason"):
        parts.append(f"hold_reason={details['hold_reason']}")
    scores = []
    for key, label in (("long_score", "L"), ("short_score", "S"), ("close_score", "C")):
        if key in details:
            scores.append(f"{label}={details[key]}")
    if scores:
        parts.append("scores[" + "/".join(scores) + "]")
    if details.get("position_action"):
        parts.append(f"action={details['position_action']}")
    return " ".join(parts)


# 信号分布统计（全局计数器）- 用于监控信号多样性
_signal_distribution: Dict[str, Dict[str, int]] = defaultdict(
    lambda: {"buy": 0, "hold": 0, "sell": 0, "short": 0, "total": 0}
)
_signal_distribution_lock = asyncio.Lock()


# P1 修复: 信号缓存价格分桶 (供 SignalCache._generate_key 使用)


def _bucket_price(price: Any) -> float:
    """价格按 ~0.1% (3位有效数字) 分桶, 作为缓存 key 的价格维度。

    例: 60685.5 / 60700.2 → 60700.0 (同桶, 可命中);
        60000 与 60700 不同桶。无效/非正价格 → 0.0。
    """
    try:
        p = float(price)
    except (TypeError, ValueError):
        return 0.0
    if p <= 0 or not math.isfinite(p):
        return 0.0
    magnitude = math.floor(math.log10(p))
    return round(p, -(magnitude - 2))


class SignalCache:
    """AI信号缓存"""

    # P1 修复: 缓存容量上限 (防长期运行无界增长)
    MAX_ENTRIES = 256

    def __init__(self, ttl_seconds: int = 900):
        # P1 修复: 补全类型标注 (signal, timestamp, confidence, entry_ttl)
        self._cache: Dict[str, Tuple[str, float, float, int]] = {}
        self._ttl = ttl_seconds

    def _generate_key(self, market_data: Dict[str, Any]) -> str:
        """生成缓存键"""
        technical = market_data.get("technical", {})
        key_data = {
            # P1 修复: 价格按 ~0.1% (3位有效数字) 分桶。
            # 旧 key 含精确价格 → 价格每周期都在变, 15min TTL 缓存
            # 命中率趋近于零, 缓存形同虚设。
            "price_bucket": _bucket_price(market_data.get("price", 0)),
            "rsi": technical.get("rsi", 50),
            "trend": technical.get("trend_direction", ""),
            "trend_strength": round(float(technical.get("trend_strength", 0)), 2),
            "price_position": round(float(technical.get("price_position", 0.5)), 2),
            "macd_hist": round(float(technical.get("macd_hist", 0)), 4),
        }
        key_str = str(sorted(key_data.items()))
        return hashlib.sha256(key_str.encode()).hexdigest()

    def get(self, market_data: Dict[str, Any]) -> Optional[str]:
        """获取缓存的信号"""
        hit = self.get_with_confidence(market_data)
        return hit[0] if hit is not None else None

    def get_with_confidence(
        self, market_data: Dict[str, Any]
    ) -> Optional[Tuple[str, float]]:
        """获取缓存的信号及其置信度（命中返回 (signal, confidence)）。

        P0-1 执行层置信度门禁需要缓存命中路径同样提供置信度，
        否则缓存的 SELL/BUY 信号永远拿不到 final_confidence。
        """
        key = self._generate_key(market_data)
        if key in self._cache:
            entry = self._cache[key]
            signal, timestamp, confidence = entry[0], entry[1], entry[2]
            entry_ttl = entry[3] if len(entry) > 3 else self._ttl
            if time.time() - timestamp < entry_ttl:
                logger.info(f"[AI缓存] 命中缓存: {signal} (置信度: {confidence:.0%})")
                return signal, confidence
        return None

    def set(self, market_data: Dict[str, Any], signal: str, confidence: float) -> None:
        """设置缓存，HOLD信号使用更短的TTL以避免掩盖新交易机会"""
        key = self._generate_key(market_data)
        hold_ttl = 60  # HOLD信号缓存60秒，更快发现新交易机会（原120→60）
        entry_ttl = self._ttl if signal.upper() != "HOLD" else hold_ttl
        self._cache[key] = (signal, time.time(), confidence, entry_ttl)
        # P1 修复: 容量上限控制 (先淘汰过期项, 仍满则淘汰最旧)
        if len(self._cache) > self.MAX_ENTRIES:
            self._evict_overflow()
        logger.debug(f"[AI缓存] 已缓存信号: {signal}, TTL={entry_ttl}s")

    def _evict_overflow(self) -> None:
        """P1: 淘汰过期条目; 仍满则按写入时间淘汰最旧条目 (FIFO)"""
        now = time.time()
        expired = [k for k, v in self._cache.items() if now - v[1] >= v[3]]
        for k in expired:
            del self._cache[k]
        while len(self._cache) >= self.MAX_ENTRIES:
            oldest_key = min(self._cache.items(), key=lambda item: item[1][1])[0]
            del self._cache[oldest_key]
            logger.debug("[AI缓存] 容量超限, 淘汰最旧条目")

    def clear(self) -> None:
        """清除缓存"""
        self._cache.clear()
        logger.info("[AI缓存] 已清除")

    def get_stats(self) -> Dict[str, Any]:
        """获取缓存统计"""
        valid_count = sum(
            1
            for _, entry in self._cache.items()
            if time.time() - entry[1] < (entry[3] if len(entry) > 3 else self._ttl)
        )
        return {
            "total_entries": len(self._cache),
            "valid_entries": valid_count,
            "ttl_seconds": self._ttl,
        }


async def log_signal_distribution(signal: str, source: str = "fusion") -> None:
    """记录信号分布（用于信号多样性监控）"""
    async with _signal_distribution_lock:
        _signal_distribution[source][signal] += 1
        _signal_distribution[source]["total"] += 1


async def get_signal_distribution() -> Dict[str, Dict[str, int]]:
    """获取信号分布统计"""
    async with _signal_distribution_lock:
        return dict(_signal_distribution)


async def log_signal_distribution_summary() -> None:
    """输出信号分布摘要日志"""
    async with _signal_distribution_lock:
        dist = dict(_signal_distribution)
        logger.info("[信号分布统计] 当前信号分布:")
        for source, counts in dist.items():
            total = counts["total"]
            if total > 0:
                buy_pct = counts["buy"] / total * 100
                hold_pct = counts["hold"] / total * 100
                sell_pct = counts["sell"] / total * 100
                logger.info(
                    f"  {source}: BUY={counts['buy']}({buy_pct:.1f}%), "
                    f"HOLD={counts['hold']}({hold_pct:.1f}%), "
                    f"SELL={counts['sell']}({sell_pct:.1f}%), "
                    f"总计={total}"
                )


class AIClient:
    """AI信号客户端 - 支持单AI/多AI融合"""

    # 重试配置
    # 2026-12-03 ⑦ 稳定性: 3→2。15m 周期内 3 次 × 90s 超时重试会吃掉
    # 近 1/4 周期 (12-01 09:44/11:03/11:05 三次 qwen38 超时共 ~4 分钟)。
    # 可经 AI_MAX_RETRIES 覆盖 (默认 2)。
    MAX_RETRIES = int(os.getenv("AI_MAX_RETRIES", "2"))
    BASE_DELAY = 1.0  # 基础延迟（秒）
    MAX_DELAY = 10.0  # 最大延迟（秒）
    BACKOFF_FACTOR = 2.0  # 退避因子

    # 缓存配置
    DEFAULT_CACHE_TTL = 900  # 默认缓存时间：15分钟

    def __init__(
        self,
        config: Optional["AIConfig"] = None,
        api_keys: Optional[Dict[str, str]] = None,
        integrator_mode: str = "standard",
        cache_ttl: int = DEFAULT_CACHE_TTL,
        enable_cache: bool = True,
        fast_lane: Optional["JevFastLane"] = None,
    ):
        from .fusion.base import get_fusion_strategy

        if config is None:
            config = AIConfig.from_env()

        self.config = config
        self.api_keys = api_keys or {}
        self._get_fusion_strategy = get_fusion_strategy

        # 初始化缓存
        self._enable_cache = enable_cache
        self._cache = SignalCache(ttl_seconds=cache_ttl) if enable_cache else None

        # 初始化信号集成器 - 平衡模式：保留风控但放宽限制
        self.integrator = AISignalIntegrator(
            IntegrationConfig(
                enable_adaptive_buy=True,
                enable_signal_optimizer=True,
                enable_high_price_filter=True,  # 开启但放宽阈值
                enable_btc_detector=True,  # 开启但放宽阈值
            )
        )

        self._metrics: Dict[str, int] = {
            "max_tokens_truncated": 0,
            "reasoning_fallback_hits": 0,
            "reasoning_fallback_misses": 0,
            "fast_lane_adopted": 0,
            "fast_lane_escalated": 0,
            "fast_lane_errors": 0,
        }

        # dream C3: 标记本次 get_signal 的信号是否来自 reasoning_content 提取(降级)。
        # 每次 get_signal 开头重置；reasoning 提取成功处置位；get_signal 末尾据此
        # 阻断降级 BUY。
        self._last_signal_degraded = False

        # 序列化 get_signal，防止并发调用在置位/判定窗口之间串扰降级标志。
        self._signal_lock: Optional[asyncio.Lock] = None

        # Jev 快车道：显式注入优先；否则按 env 自建
        # （AI_FAST_LANE=off 时返回 None，保持现状行为）
        self._fast_lane: Optional[JevFastLane] = (
            fast_lane if fast_lane is not None else self._init_fast_lane()
        )

        # P1 决策日志：本次 get_signal 的信号溯源（各层中间结果）
        self._last_signal_trace: Dict[str, Any] = {}
        self._provider_health: Dict[str, Dict[str, Any]] = {}
        # P1: 最近一次实际使用的 LLM provider（single=default_provider，fusion="fusion"）
        self._last_llm_provider: str = ""

    def _init_fast_lane(self) -> Optional[JevFastLane]:
        """启用时从 env 构建 Jev 快车道；禁用时返回 None（保持现状行为）。"""
        mode = os.getenv("AI_FAST_LANE", "off").strip().lower()
        if mode == "off":
            return None
        fast_lane = JevFastLane.from_env()
        logger.info(
            "[Jev快车道] 已启用 mode=%s model=%s "
            "阈值=buy:%s/sell:%s/hold:%s risk_gate:%s",
            mode,
            fast_lane.config.model,
            fast_lane.config.conf_buy,
            fast_lane.config.conf_sell,
            fast_lane.config.conf_hold,
            fast_lane.config.risk_noul_gate,
        )
        return fast_lane

    async def _get_llm_signal(
        self, market_data: Dict[str, Any], jev_context: Optional[str] = None
    ) -> Tuple[str, float]:
        """获取 LLM 原始信号（single/fusion），可携带 Jev 快车道初读上下文。"""
        if self.config.mode == "single":
            return await self._get_single_signal(market_data, jev_context=jev_context)
        return await self._get_fusion_signal(market_data, jev_context=jev_context)

    def _get_normalized_fusion_weights(self) -> Dict[str, float]:
        """返回融合提供商完整且归一化的权重。"""
        providers = self.config.fusion_providers or ["deepseek", "kimi"]
        configured = self.config.fusion_weights or {}

        candidate: Dict[str, float] = {}
        for provider in providers:
            value = configured.get(provider, 0.0)
            candidate[provider] = value if value > 0 else 0.0

        positive_total = sum(candidate.values())
        if positive_total <= 0:
            equal = 1.0 / len(providers)
            return {provider: equal for provider in providers}

        normalized = {
            provider: value / positive_total for provider, value in candidate.items()
        }
        return normalized

    def update_integrator_config(self, params: Dict[str, float]) -> None:
        """更新集成器配置（用于自适应参数调整）

        Args:
            params: 参数字典，包含 adaptive_buy_condition 和 signal_optimizer 参数
        """
        # 更新 AdaptiveBuyCondition 配置
        if self.integrator.adaptive_buy:
            adaptive_cfg = self.integrator.adaptive_buy.conditions

            if "oversold_rsi_max" in params:
                adaptive_cfg.oversold_rsi_max = params["oversold_rsi_max"]
            if "oversold_momentum_min" in params:
                adaptive_cfg.oversold_momentum_min = params["oversold_momentum_min"]
            if "oversold_trend_strength_min" in params:
                adaptive_cfg.oversold_trend_strength_min = params[
                    "oversold_trend_strength_min"
                ]
            if "oversold_bb_position_max" in params:
                adaptive_cfg.oversold_bb_position_max = params[
                    "oversold_bb_position_max"
                ]
            if "oversold_position_factor" in params:
                adaptive_cfg.oversold_position_factor = params[
                    "oversold_position_factor"
                ]
            if "support_price_position_max" in params:
                adaptive_cfg.support_price_position_max = params[
                    "support_price_position_max"
                ]
            if "support_position_factor" in params:
                adaptive_cfg.support_position_factor = params["support_position_factor"]

        # 更新 SignalOptimizer 配置
        if self.integrator.signal_optimizer:
            optimizer_cfg = self.integrator.signal_optimizer.config

            if "confidence_floor" in params:
                optimizer_cfg.confidence_floor = params["confidence_floor"]
            if "rapid_change_threshold" in params:
                optimizer_cfg.rapid_change_threshold = params["rapid_change_threshold"]

        logger.info(f"[AIClient] 集成器配置已更新: {list(params.keys())}")

    async def get_signal(self, market_data: Dict[str, Any]) -> str:
        """获取交易信号，返回: buy / hold / sell"""
        # 序列化同一 AIClient 上的 get_signal 调用，
        # 防止 _last_signal_degraded 在并发调用的置位/判定窗口之间串扰。
        if self._signal_lock is None:
            self._signal_lock = asyncio.Lock()
        async with self._signal_lock:
            # dream C3: 重置降级标记，保证只反映本次 get_signal 的信号来源
            self._last_signal_degraded = False

            # P1: 重置信号溯源（只反映本次 get_signal）
            self._last_signal_trace = {
                "cache_hit": False,
                "jev": None,
                "llm": None,
                "integrator": None,
            }

            # AQ-015 B4⑨ (AQ-009#11): 缓存命中不再跳过集成层。
            # 旧行为: 命中分支直接返回缓存信号, 跳过 integrator.process,
            # 直调路径写入的集成语义字段 (is_high_risk/is_low_opportunity/
            # price_level) 在命中路径缺失, 后段安全层 (R/R 过滤、翻转守卫、
            # BTC 检测、降级阻断等) 全部被绕过, 两路径语义不一致。
            # 现行为: 缓存值作为 original_signal/original_confidence 输入
            # integrator.process, 与直调路径共用同一下游代码。
            from_cache = False
            if self._enable_cache and self._cache:
                cached = self._cache.get_with_confidence(market_data)
                if cached is not None:
                    from_cache = True
                    original_signal, original_confidence = cached
                    self._last_signal_trace["cache_hit"] = True

            if from_cache:
                # 命中路径: 跳过 LLM/快车道, 直落集成层 (下方共用代码)
                pass
            # 获取原始信号（Jev 快车道优先；低置信/故障时升级 LLM）
            elif self._fast_lane is not None:
                fast_result = await self._fast_lane.decide(market_data)
                # P1: Jev 段（adopted/escalated 都记录）
                self._last_signal_trace["jev"] = {
                    "choice": fast_result.signal,
                    "confidence": fast_result.confidence,
                    "probabilities": fast_result.probabilities,
                    "reason": fast_result.reason,
                    "latency_ms": fast_result.latency_ms,
                    "mode": self._fast_lane.config.mode,
                    "risk_noul": fast_result.risk_noul,
                    "choppy_noul": fast_result.choppy_noul,
                }
                if fast_result.adopted:
                    # 采用路径：跳过 LLM，但信号仍走下游集成器安全层
                    # （adopted 与 escalated 共用同一下游，spec 关键不变式）
                    self._metrics["fast_lane_adopted"] += 1
                    original_signal = fast_result.signal or "hold"
                    original_confidence = fast_result.confidence
                    await log_signal_distribution(original_signal, source="jev")
                    logger.info(
                        "[AI请求] Jev快车道采用: %s " "(置信=%.2f, %dms, 跳过LLM)",
                        original_signal,
                        original_confidence,
                        fast_result.latency_ms,
                    )
                else:
                    self._metrics["fast_lane_escalated"] += 1
                    original_signal, original_confidence = await self._get_llm_signal(
                        market_data, jev_context=fast_result.jev_context
                    )
                    # P1: LLM 段（升级路径）
                    self._last_signal_trace["llm"] = {
                        "provider": self._last_llm_provider
                        or self.config.default_provider,
                        "signal": original_signal,
                        "confidence": original_confidence,
                        "jev_context_injected": fast_result.jev_context is not None,
                    }
            else:
                original_signal, original_confidence = await self._get_llm_signal(
                    market_data
                )
                # P1: LLM 段（快车道关闭时）
                self._last_signal_trace["llm"] = {
                    "provider": self._last_llm_provider or self.config.default_provider,
                    "signal": original_signal,
                    "confidence": original_confidence,
                    "jev_context_injected": False,
                }

            # 使用集成器优化信号
            # 注意：融合器返回的 confidence 已经是 0-1 范围，不需要再除以 100
            confidence_float = original_confidence if original_confidence else 0.50
            result = self.integrator.process(
                market_data=market_data,
                original_signal=original_signal,
                original_confidence=confidence_float,
            )
            market_data["ai_final_confidence"] = result.final_confidence
            market_data["final_confidence"] = result.final_confidence
            market_data["is_high_risk"] = result.is_high_risk
            market_data["is_low_opportunity"] = result.is_low_opportunity
            market_data["price_level"] = result.price_level

            # 记录集成过程
            if result.adjustments_made:
                for adj in result.adjustments_made:
                    logger.info(f"  [集成优化] {adj}")

            # dream C3: 降级 BUY 阻断（根因 R5）。
            # 仅处理终态 BUY；SELL/SHORT/HOLD 不受影响；kill-switch 由
            # AIConfig.block_degraded_buy (env AI_BLOCK_DEGRADED_BUY) 控制。
            if (
                self._last_signal_degraded
                and getattr(self.config, "block_degraded_buy", True)
                and str(result.final_signal).strip().upper() == "BUY"
            ):
                logger.warning(
                    "[AI降级] 降级reasoning信号判定为BUY，阻断为HOLD "
                    "(block_degraded_buy 生效，避免降级信号开多)"
                )
                market_data["ai_degraded_buy_blocked"] = True
                result.final_signal = "HOLD"

            # P1: 集成器段（记录最终信号/置信度/调整项）。
            # 置于 degraded-buy 改写之后：final_signal 与实际返回严格一致
            # （降级路径改写为 HOLD 后，trace 记录改写后的值）。
            # AQ-015 B4⑨: 缓存命中路径的 adjustments 以 "cache_hit" 打头
            # (P0-1 溯源语义保留), 后接集成器真实调整项。
            trace_adjustments: list = []
            if from_cache:
                trace_adjustments.append("cache_hit")
            trace_adjustments.extend(result.adjustments_made or [])
            self._last_signal_trace["integrator"] = {
                "original_signal": original_signal,
                "original_confidence": confidence_float,
                "final_signal": result.final_signal,
                "final_confidence": result.final_confidence,
                "adjustments": trace_adjustments,
            }

            # 写入缓存
            # AQ-015 B4⑨ 写入点调整: 缓存集成前的 AI 原始判断
            # (original_signal/original_confidence), 而非集成终态:
            # - 命中时以原始值为输入重跑集成层, 可精确复现直调路径终态
            #   (若缓存终态再作为输入二次集成, SignalOptimizer 等阶段会
            #   对已调整值叠加折扣/加成, 每次命中复合漂移);
            # - 避免缓存已被降级的信号 (集成层临时降级不污染缓存,
            #   下个命中周期重新裁决);
            # - 副作用: HOLD 短 TTL 判定 (set 内) 改按 AI 原始信号口径。
            if self._enable_cache and self._cache:
                self._cache.set(
                    market_data, original_signal, confidence_float
                )

            return result.final_signal

    @staticmethod
    def _provider_label(provider: str) -> str:
        """提供商日志展示名。

        2026-12-05: 有 display_name 的提供商只显示渠道标识
        (如 qwen38 → "QWEN_SELF_BUILT:qwen4-35b-a3b-fp8")——provider ID
        "qwen38" 是跟随旧模型命名的历史 ID, 2026-12-05 已渠道化更名为
        qwen_self_built (resolve_provider 统一转换); 无 display_name 的
        提供商原样返回。
        """
        try:
            display = get_provider_config(provider).get("display_name")
        except Exception:
            display = None
        return display if display else provider

    async def _get_single_signal(
        self, market_data: Dict[str, Any], jev_context: Optional[str] = None
    ) -> tuple:
        """单AI模式，返回 (signal, confidence)"""
        provider = resolve_provider(self.config.default_provider)
        self._last_llm_provider = provider
        api_key = self.api_keys.get(provider, "")
        logger.info(f"[AI请求] 单AI模式, 提供商: {self._provider_label(provider)}")

        # 使用带重试的调用
        response = await self._call_ai_with_retry(
            provider, market_data, api_key, jev_context
        )
        signal, confidence = parse_response(response)

        # 归一化置信度: parse_response 返回 0-100 整数，统一转为 0-1 浮点数
        confidence_normalized = (
            confidence / 100.0
            if confidence is not None and confidence > 1
            else confidence
        )

        await log_signal_distribution(signal, source=provider)
        logger.info(
            f"[AI响应] 提供商={self._provider_label(provider)}, 信号={signal}, "
            f"置信度={confidence}% (归一化={confidence_normalized})"
        )
        # 2026-12-21 建议 1: 记录 LLM 决策理由与三向评分 (原实现丢弃)
        decision_line = format_decision_details(extract_decision_details(response))
        if decision_line:
            logger.info(
                f"[AI决策细节] 提供商={self._provider_label(provider)}, {decision_line}"
            )
        return signal, confidence_normalized

    async def _get_fusion_signal(
        self, market_data: Dict[str, Any], jev_context: Optional[str] = None
    ) -> tuple:
        """多AI融合模式 - 并行调用多个AI并融合结果"""
        self._last_llm_provider = "fusion"
        providers = [resolve_provider(p) for p in self.config.fusion_providers]
        fusion_weights = self._get_normalized_fusion_weights()
        logger.info(
            f"[AI请求] 多AI融合模式, 提供商列表: "
            f"{[self._provider_label(p) for p in providers]}"
        )

        # 并行调用（带重试机制）
        tasks = []
        for provider in providers:
            api_key = self.api_keys.get(provider, "")
            tasks.append(
                self._call_ai_with_retry(provider, market_data, api_key, jev_context)
            )

        logger.info(f"[AI请求] 开始并行调用 {len(tasks)} 个AI提供商...")
        responses = await asyncio.gather(*tasks, return_exceptions=True)

        signals = []
        confidences: Dict[str, float] = {}
        failed_providers = []

        for provider, response in zip(providers, responses):
            if isinstance(response, Exception):
                logger.error(f"[AI错误] {provider} 调用失败: {response}")
                failed_providers.append(provider)
                continue

            if not isinstance(response, str):
                logger.error(f"[AI错误] {provider} 响应类型异常: {type(response)}")
                failed_providers.append(provider)
                continue

            try:
                signal, confidence = parse_response(response)
                # 归一化置信度: parse_response 返回 0-100 整数，统一转为 0-1 浮点数
                confidence_normalized = (
                    confidence / 100.0
                    if confidence is not None and confidence > 1
                    else confidence
                )
                logger.debug(f"[AI原始响应] {provider}: {response}")
                # AQ-018 P1-1 修复: 统一默认置信度口径——解析失败先置 0.50
                # 再入 signals 列表/confidences 字典。
                # 旧行为: 列表项保留 None, 且该 provider 不进 confidences →
                # weighted.py 对缺失置信度实际按 0.7 加权, 与下行日志声称的
                # "使用默认0.50" 不一致 (日志口径 ≠ 实际口径, 双模型融合下
                # 直接扭曲融合权重)。修复后客户端路径 confidence 恒非 None,
                # 默认口径统一为 0.50; weighted.py 的 0.7 回退仅对绕过客户端
                # 直调策略的调用方保留 (生产无此路径)。
                if confidence_normalized is None:
                    confidence_normalized = 0.50
                    logger.warning(f"[AI响应] {provider}: 置信度解析失败，使用默认0.50")
                signals.append(
                    {
                        "provider": provider,
                        "signal": signal,
                        "confidence": confidence_normalized,
                    }
                )
                confidences[provider] = confidence_normalized
                conf_str = (
                    f"{confidence}% (归一化={confidence_normalized})"
                    if confidence is not None
                    else "N/A"
                )
                logger.info(
                    f"[AI响应] {self._provider_label(provider)}: "
                    f"信号={signal}, 置信度={conf_str}"
                )
                # 2026-12-21 建议 1: 融合模式同样记录决策细节
                decision_line = format_decision_details(
                    extract_decision_details(response)
                )
                if decision_line:
                    logger.info(
                        f"[AI决策细节] {self._provider_label(provider)}: {decision_line}"
                    )
            except Exception as e:
                logger.error(f"[AI解析错误] {provider}: {e}")
                failed_providers.append(provider)

        # 记录失败的提供商
        if failed_providers:
            logger.warning(
                "[AI融合] 以下提供商调用失败: "
                f"{failed_providers}, 成功: "
                f"{[p for p in providers if p not in failed_providers]}"
            )

        # 如果所有提供商都失败，直接返回默认HOLD信号，不再尝试备用方案
        if not signals:
            logger.warning("[AI融合] 所有AI提供商都失败，尝试 fallback 提供商")
            return await self._fallback_fusion(market_data, jev_context)

        # 使用融合策略
        strategy = self._get_fusion_strategy(self.config.fusion_strategy)

        # 传递market_data以支持动态阈值计算
        fused_signal = strategy.fuse(
            signals,
            fusion_weights,
            self.config.fusion_threshold,
            confidences=confidences,
            market_data=market_data,
        )

        # 使用融合结果中的标准评分输出，避免与具体策略实现解耦失效
        max_score = max(fused_signal.scores.values()) if fused_signal.scores else 0.0
        is_valid = fused_signal.is_valid

        logger.info(
            f"[AI融合] 结果: {fused_signal.signal} "
            f"(信号值:{max_score:.2f}, 阈值:{fused_signal.threshold:.2f}, 有效:{is_valid}, "
            f"策略:{fused_signal.strategy_used})"
        )

        # 记录信号分布
        await log_signal_distribution(fused_signal.signal, source="fusion")

        # 返回信号和置信度
        return fused_signal.signal, fused_signal.confidence

    async def _fallback_fusion(
        self, market_data: Dict[str, Any], jev_context: Optional[str] = None
    ) -> tuple:
        """备用融合方案 - 当主提供商失败时使用"""
        record_fallback_invocation()
        preferred_order = ["gemini", "qwen", "openai", "deepseek", "kimi", "minimax"]
        seen = set()
        fallback_providers = []

        # 优先使用不在主融合链路中的 provider，避免重复失败路径
        for provider in preferred_order:
            if provider in seen:
                continue
            seen.add(provider)
            if provider in self.config.fusion_providers:
                continue
            fallback_providers.append(provider)

        for provider in self.config.fusion_providers:
            if provider not in seen:
                fallback_providers.append(provider)
                seen.add(provider)

        available = []

        for provider in fallback_providers:
            if provider in self.api_keys:
                available.append(provider)

        if not available:
            logger.warning("[AI融合-备用] 无可用备用提供商，返回默认HOLD信号")
            return "hold", 0.40

        logger.info(f"[AI融合-备用] 使用备用提供商: {available}")

        for provider in available:
            try:
                api_key = self.api_keys.get(provider, "")
                response = await self._call_ai_with_retry(
                    provider, market_data, api_key, jev_context
                )
                signal, confidence = parse_response(response)
                # 归一化置信度: parse_response 返回 0-100 整数，统一转为 0-1 浮点数
                confidence_normalized = (
                    confidence / 100.0
                    if confidence is not None and confidence > 1
                    else confidence
                )
                logger.info(
                    f"[AI融合-备用] {provider}: 信号={signal}, "
                    f"置信度={confidence}% (归一化={confidence_normalized})"
                )
                await log_signal_distribution(signal, source=f"fallback_{provider}")
                return signal, confidence_normalized if confidence_normalized else 0.40
            except Exception as e:
                logger.error(f"[AI融合-备用] {provider} 失败: {e}")
                continue

        return "hold", 0.40

    async def _call_ai_with_retry(
        self,
        provider: str,
        market_data: Dict[str, Any],
        api_key: str,
        jev_context: Optional[str] = None,
    ) -> str:
        """带指数退避重试的AI调用"""
        last_error = None

        for attempt in range(self.MAX_RETRIES):
            try:
                response = await self._call_ai(
                    provider, market_data, api_key, jev_context
                )
                health = self._provider_health.setdefault(provider, {})
                if health.get("consecutive_failures", 0):
                    logger.info("[AI健康] 提供商 %s 已恢复", provider)
                health.update(
                    status="healthy",
                    consecutive_failures=0,
                    error_category=None,
                    last_success_at=time.time(),
                )
                return response
            except Exception as e:
                last_error = e

                # 计算延迟时间（指数退避）
                delay = min(
                    self.BASE_DELAY * (self.BACKOFF_FACTOR**attempt), self.MAX_DELAY
                )

                # 判断是否应该重试
                should_retry = self._should_retry_error(e, provider, attempt)

                if should_retry and attempt < self.MAX_RETRIES - 1:
                    logger.warning(
                        f"[AI重试] {provider} 第{attempt + 1}次失败: {e}, "
                        f"{delay:.1f}秒后重试..."
                    )
                    await asyncio.sleep(delay)
                else:
                    logger.error(
                        f"[AI重试] {provider} 最终失败 (尝试{attempt + 1}次): {e}"
                    )
                    break

        if last_error is None:
            raise RuntimeError(f"AI[{provider}] 调用失败，且未捕获到明确异常")

        health = self._provider_health.setdefault(provider, {})
        health.update(
            status="unavailable",
            consecutive_failures=health.get("consecutive_failures", 0) + 1,
            error_category=self._error_category(last_error),
            last_failure_at=time.time(),
        )
        logger.warning(
            "[AI健康] 提供商=%s 类别=%s 连续失败=%d",
            provider,
            health["error_category"],
            health["consecutive_failures"],
        )
        raise last_error

    @staticmethod
    def _error_category(error: Exception) -> str:
        """分类供监控使用，不保存包含凭据或响应正文的异常字符串。"""
        message = str(error).lower()
        if any(
            token in message
            for token in ("401", "403", "invalid token", "unauthorized")
        ):
            return "authentication"
        if "429" in message or "too many requests" in message:
            return "rate_limit"
        if "timeout" in message or "超时" in message:
            return "timeout"
        if "http 50" in message:
            return "server"
        if "connection" in message or "网络" in message:
            return "network"
        return "other"

    def get_provider_health(self) -> Dict[str, Dict[str, Any]]:
        """返回不含敏感正文的提供商健康快照。"""
        return copy.deepcopy(self._provider_health)

    def _should_retry_error(
        self, error: Exception, provider: str, attempt: int
    ) -> bool:
        """判断是否应该重试"""
        error_str = str(error).lower()
        if self._error_category(error) == "authentication":
            return False

        # 不重试的错误（客户端问题或服务器过载，不会因重试而解决）
        no_retry_keywords = [
            "余额不足",
            "insufficient balance",
            "quota",
            "limit",
            "engine_overloaded",
        ]

        for keyword in no_retry_keywords:
            if keyword in error_str:
                logger.info(f"[AI重试] {provider} 遇到不需重试的错误: {keyword}")
                return False

        # 始终重试的错误类型
        # 注意：_call_ai 抛出的包装消息是中文（如"请求超时"/"网络错误"），
        # 英文关键词必须与中文关键词并存，否则重试逻辑对全部包装错误失效
        # （2026-10-04 生产事故：qwen38 超时"尝试1次"即放弃，整周期中止）
        retry_keywords = [
            "connection",
            "timeout",
            "reset by peer",
            "network",
            "ssl",
            "certificate",
            "temporary",
            "too many requests",
            "429",
            "超时",
            "网络错误",
            "http 50",  # 500-509 服务端瞬时错误（502/503/504 代理/过载/超时）
        ]

        for keyword in retry_keywords:
            if keyword in error_str:
                return True

        # Kimi API 特定优化 - 晚间时段更容易连接失败
        if provider == "kimi" and attempt < 2:
            logger.debug(f"[AI重试] Kimi API 第{attempt + 1}次尝试，支持重试")
            return True

        return False

    async def _call_ai(
        self,
        provider: str,
        market_data: Dict[str, Any],
        api_key: str,
        jev_context: Optional[str] = None,
    ) -> str:
        """调用单个AI - 差异化"""
        aiohttp_module = importlib.import_module("aiohttp")

        # 获取提供商配置
        config = get_provider_config(provider)

        # 根据 provider 生成差异化 prompt
        # jev_context: Jev 快车道升级时的初读上下文（None → 与旧版 prompt 一致）
        prompt = build_prompt(market_data, provider=provider, jev_context=jev_context)

        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }

        data = {
            "model": config["model"],
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": 100,
        }

        # MiniMax / DeepSeek / 自建 ninfer (Qwen4 系) 使用推理模型，思考过程长，需要更多 output tokens
        # DeepSeek Thinking Mode 的 max_tokens 包含 CoT（链式思考）部分
        # 原800tokens导致reasoning消耗完全部配额，content为空 → 默认hold
        # 2026-11: qwen38 3000→8000 (11-19/11-21 两次截断降级: content 为空
        # 从 reasoning_content 提取信号, 质量打折)
        reasoning_max_tokens = self._reasoning_max_tokens(provider)
        if reasoning_max_tokens > 0:
            data["max_tokens"] = reasoning_max_tokens

        # 根据提供商类型设置不同的超时时间
        timeout_config = self._get_timeout_config(provider)

        try:
            async with aiohttp_module.ClientSession() as session:
                async with session.post(
                    config["base_url"],
                    headers=headers,
                    json=data,
                    timeout=timeout_config,
                ) as response:
                    # 检查HTTP状态码
                    if response.status != 200:
                        response_text = await response.text()
                        sanitized_body = _redact_sensitive_text(response_text, 200)
                        logger.error(
                            f"AI[{provider}]HTTP错误: status={response.status}, "
                            f"body={sanitized_body}"
                        )
                        if provider == "gemini":
                            record_gemini_request(False)
                        raise ValueError(f"AI[{provider}]HTTP {response.status}")
                    result = await response.json()
                    # 检查响应是否包含有效的choices字段
                    if "choices" not in result or not result["choices"]:
                        error_info = result.get("error", {})
                        error_msg = error_info.get("message", str(result))
                        error_type = error_info.get("type", "unknown")

                        if (
                            "balance" in error_msg.lower()
                            or "insufficient" in error_msg.lower()
                        ):
                            logger.error(
                                f"AI[{provider}]余额不足: "
                                f"{_redact_sensitive_text(error_msg)}"
                            )
                            raise ValueError(
                                f"AI[{provider}]余额不足，请检查API账户余额"
                            )
                        elif error_msg:
                            sanitized_error = _redact_sensitive_text(error_msg)
                            # Gemini 常见鉴权错误映射
                            if provider == "gemini" and (
                                "api key" in error_msg.lower()
                                or "permission" in error_msg.lower()
                                or "invalid" in error_msg.lower()
                            ):
                                record_gemini_request(False)
                                raise ValueError(
                                    "AI[gemini]鉴权失败，请检查 "
                                    "GEMINI_API_KEY/GOOGLE_API_KEY"
                                )
                            logger.error(
                                f"AI[{provider}]API错误 [{error_type}]: "
                                f"{sanitized_error}"
                            )
                            if provider == "gemini":
                                record_gemini_request(False)
                            raise ValueError(f"AI[{provider}]请求失败 [{error_type}]")
                        else:
                            logger.error(f"AI[{provider}]响应格式错误: {result}")
                            if provider == "gemini":
                                record_gemini_request(False)
                            raise ValueError(
                                f"AI[{provider}]响应缺少choices字段: " f"{result}"
                            )
                    message = result["choices"][0]["message"]
                    content = message.get("content", "") or ""
                    # DeepSeek Thinking Mode: content 可能为空，
                    # 推理内容在 reasoning_content 中
                    if not content.strip() and message.get("reasoning_content"):
                        reasoning_text = message.get("reasoning_content", "")
                        self._metrics["max_tokens_truncated"] += 1
                        logger.warning(
                            f"AI[{provider}] content为空但存在reasoning_content，"
                            "Thinking Mode可能因max_tokens不足导致最终答案被截断"
                        )
                        # 尝试从reasoning_content末尾提取信号决策
                        extracted = self._extract_signal_from_reasoning(reasoning_text)
                        if extracted:
                            content = extracted
                            self._metrics["reasoning_fallback_hits"] += 1
                            # dream C3: 信号来自 reasoning_content 提取，标记为降级
                            self._last_signal_degraded = True
                            logger.info(
                                f"AI[{provider}] 从reasoning_content提取到信号文本: "
                                f"{content[:100]} (降级标记)"
                            )
                        else:
                            self._metrics["reasoning_fallback_misses"] += 1
                            logger.warning(
                                f"AI[{provider}] reasoning_content中也无法提取信号，"
                                "将触发重试"
                            )
                    if provider == "gemini":
                        record_gemini_request(True)
                    return content.strip()

        except ValueError:
            raise
        except aiohttp_module.ClientError as e:
            logger.error(f"AI[{provider}]网络错误: {type(e).__name__}: {e}")
            if provider == "gemini":
                record_gemini_request(False)
            raise ValueError(f"AI[{provider}]网络错误: {e}") from e
        except asyncio.TimeoutError:
            logger.error(f"AI[{provider}]请求超时")
            if provider == "gemini":
                record_gemini_request(False)
            raise ValueError(f"AI[{provider}]请求超时")
        except Exception as e:
            logger.error(f"AI[{provider}]调用失败: {type(e).__name__}: {e}")
            if provider == "gemini":
                record_gemini_request(False)
            raise

    def _reasoning_max_tokens(self, provider: str) -> int:
        """推理模型（thinking mode）的 max_tokens 配置。

        思考过程消耗 output tokens, 配额不足时最终答案被截断 →
        content 为空 → 降级从 reasoning_content 提取信号 (质量打折)。
        2026-11 日志: qwen38 3000 配额两次截断, 提升到 8000。
        2026-12-05: 支持环境变量覆盖 AI_MAX_TOKENS_{PROVIDER}
        (如 AI_MAX_TOKENS_QWEN38=12000)——换 qwen4-35b-a3b-fp8 后思考链
        长度未知, 先默认不变, 观察 max_tokens_truncated 指标后再调。
        非推理模型返回 0 (不覆盖默认 100)。
        """
        defaults = {
            "minimax": 3000,
            "deepseek": 3000,
            # 2026-12-05: qwen38 → qwen_self_built (渠道化更名)
            "qwen_self_built": 8000,  # 2000→3000→8000 (2026-11 截断修复)
            # AQ-018: deepseek-v41-flash-unbound 同为自建端点推理模型,
            # 参照 qwen_self_built 取 8000 (思考链长度未知, 先同档观察
            # max_tokens_truncated 指标; 可经 AI_MAX_TOKENS_DEEPSEEK_V41_FLASH 覆盖)
            "deepseek_v41_flash": 8000,
        }
        value = defaults.get(resolve_provider(provider), 0)
        env_key = f"AI_MAX_TOKENS_{resolve_provider(provider).upper()}"
        env_override = os.getenv(env_key)
        if env_override:
            try:
                value = int(env_override)
            except ValueError:
                logger.warning(
                    "AI[%s] 环境变量 %s=%r 非法, 使用默认 max_tokens",
                    provider,
                    env_key,
                    env_override,
                )
        return value

    def _get_timeout_config(self, provider: str) -> Any:
        """获取提供商特定超时配置"""
        aiohttp_module = importlib.import_module("aiohttp")
        timeout_map = {
            "kimi": 90,  # Kimi 晚间慢，增加到 90 秒
            "deepseek": 60,
            "openai": 60,
            "qwen": 45,
            "gemini": 75,
            "minimax": 120,  # MiniMax 可能需要更长超时
            # 2026-12-03 ⑦: 90→45s (超时重试总预算 <= ~1.5min)
            # 2026-12-05: qwen38 → qwen_self_built (渠道化更名)
            "qwen_self_built": 45,
            # AQ-018: 与 qwen_self_built 同端点同代理, 超时预算对齐 45s
            # (重试总预算 <= ~1.5min, 15m 周期内可容纳; 可经
            # AI_TIMEOUT_DEEPSEEK_V41_FLASH_SECONDS 覆盖)
            "deepseek_v41_flash": 45,
        }

        # 2026-12-03 ⑦: 支持环境变量覆盖 (如 AI_TIMEOUT_QWEN_SELF_BUILT_SECONDS=30)
        provider = resolve_provider(provider)
        env_key = f"AI_TIMEOUT_{provider.upper()}_SECONDS"
        env_override = os.getenv(env_key)
        if env_override:
            try:
                timeout_seconds = int(env_override)
            except ValueError:
                logger.warning(
                    "AI[%s] 环境变量 %s=%r 非法, 使用默认超时",
                    provider,
                    env_key,
                    env_override,
                )
        else:
            timeout_seconds = timeout_map.get(provider, 60)
        # 连接阶段独立短超时：端点 TCP 挂起时 15s 快速失败而非耗完推理预算，
        # 为周期内的指数退避重试留出空间；健康端点连接 <1s，正常路径无影响
        return aiohttp_module.ClientTimeout(total=timeout_seconds, sock_connect=15)

    @staticmethod
    def _extract_signal_from_reasoning(reasoning_text: str) -> str:
        """从reasoning_content末尾提取信号决策文本。

        DeepSeek Thinking Mode在max_tokens不足时，最终答案可能
        只存在于reasoning_content的推理链末尾而非content字段。
        """
        if not reasoning_text or not reasoning_text.strip():
            return ""

        tail = reasoning_text[-500:] if len(reasoning_text) > 500 else reasoning_text
        tail_lower = tail.lower()

        signal_keywords = [
            ("buy", r"\bbuy\b"),
            ("sell", r"\bsell\b"),
            ("hold", r"\bhold\b"),
            ("short", r"\bshort\b"),
            ("buy", r"买入"),
            ("sell", r"卖出"),
            ("hold", r"持有|观望"),
        ]
        for signal, pattern in signal_keywords:
            if re.search(pattern, tail_lower):
                return f"{signal} confidence:70%"

        return ""

    def get_last_signal_trace(self) -> Dict[str, Any]:
        """返回本次 get_signal 的信号溯源（P1 决策日志数据源；未调用过返回 {}）。"""
        return copy.deepcopy(self._last_signal_trace)

    def get_metrics(self) -> Dict[str, int]:
        """返回当前累计的监控指标快照（用于诊断和报告）。"""
        metrics = dict(self._metrics)
        if self._fast_lane is not None:
            metrics.update(self._fast_lane.get_stats())
            metrics["fast_lane_circuit_open"] = int(
                self._fast_lane.breaker.get_stats()["circuit_state"] != "closed"
            )
        return metrics


async def get_signal(market_data: Dict[str, Any], mode: str = "single") -> str:
    """便捷函数"""
    client = AIClient()
    return await client.get_signal(market_data)

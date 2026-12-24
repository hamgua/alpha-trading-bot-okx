"""启动运行标识辅助（纯函数，无副作用）。

背景 (dream 2026-09-14-trading-loss-analysis):
    日志根因分析时发现无法从运行日志判断"实际加载的是哪个代码版本"
    （提交时间 ≠ 长驻进程加载时间，且各日日志均从周期中途开始、无版本标记）。
    本模块提供无副作用的启动标识生成逻辑，供入口在启动时记录，
    使后续日志可追溯代码版本。仅标准库实现，测试中可直接导入
    （不会像导入 ``main`` 那样在导入期触发 ``load_dotenv``）。
"""

from __future__ import annotations

import logging
import os
import subprocess
from typing import TYPE_CHECKING, Mapping, Optional, Tuple

if TYPE_CHECKING:  # 仅类型检查期导入，避免运行期耦合与循环依赖
    from alpha_trading_bot.config.models import Config

logger = logging.getLogger(__name__)


def _clean(value: str) -> str:
    """单行化消毒：将回车/换行替换为空格并去首尾空白，防止日志换行注入。"""
    return value.replace("\r", " ").replace("\n", " ").strip()


def git_commit_short(timeout: float = 5.0) -> str:
    """返回当前 git 短提交号（best-effort，绝不抛出）。

    Args:
        timeout: 子进程超时（秒），避免在无 git / git 卡住时阻塞启动。

    Returns:
        git 短提交号；无 git / 命令非 0 返回 / 空输出 / 异常时返回 ``"unknown"``。

    Note:
        依赖进程工作目录为 git 仓库根（``subprocess`` 未指定 ``cwd``）；
        从仓库外启动将得到 ``"unknown"``（best-effort，可接受）。
    """
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except Exception as exc:  # noqa: BLE001 - best-effort，任何失败都降级为 unknown
        logger.debug("获取 git commit 失败: %s: %s", type(exc).__name__, exc)
        return "unknown"
    if proc.returncode != 0:
        logger.debug(
            "git rev-parse 非 0 返回: %s, stderr=%s",
            proc.returncode,
            (proc.stderr or "").strip(),
        )
        return "unknown"
    commit = (proc.stdout or "").strip()
    return commit if commit else "unknown"


def resolve_commit(
    env: Optional[Mapping[str, str]] = None,
    timeout: float = 5.0,
) -> str:
    """解析版本提交号：GIT_COMMIT 环境变量（构建期注入）> git 仓库 > unknown。

    Docker 镜像内通常没有 .git 目录，构建期可通过 ``--build-arg GIT_COMMIT=xxx``
    注入提交号（见 Dockerfile）；本地运行则回落到 ``git_commit_short()``
    读取当前仓库。best-effort，绝不抛出。

    Args:
        env: 环境变量映射（默认 ``os.environ``；测试可注入）。
        timeout: git 子进程超时（秒）。

    Returns:
        短提交号；GIT_COMMIT 未设置/为空/为 ``unknown`` 且 git 不可用时
        返回 ``"unknown"``。
    """
    source_env: Mapping[str, str] = os.environ if env is None else env
    raw = (source_env.get("GIT_COMMIT") or "").strip()
    if raw and raw.lower() != "unknown":
        # 与 git_commit_short 同口径：取首个 token，防多行注入
        return _clean(raw).split()[0]
    return git_commit_short(timeout=timeout)


def _fmt_bool(value: bool) -> str:
    """布尔值统一小写输出（与启动标识行风格一致）。"""
    return "true" if value else "false"


def _fingerprint_source(env_vars: Tuple[str, ...], env: Mapping[str, str]) -> str:
    """来源判定：对应环境变量存在 → env（覆盖），否则 → default（代码默认）。

    仅检查 ``env`` 映射中的键存在性，与 ``Config.from_env()`` 的
    ``os.getenv`` 读取路径同源，不新增配置读取路径、不读取 .env 文件内容。
    """
    return "env" if any(name in env for name in env_vars) else "default"


def build_config_fingerprint(
    config: "Config",
    mode: str = "unknown",
    mode_source: str = "default",
    symbol_source: str = "default",
    env: Optional[Mapping[str, str]] = None,
) -> str:
    """构造单行"配置指纹"：关键有效配置 + 来源标记（env 覆盖 / 代码默认）。

    背景 (AQ-013C)：生产 .env 覆盖代码默认（杠杆/RSI 阈值/犹豫带开关等）
    而无从对账。本函数在启动时输出影响交易行为的关键有效配置及其来源，
    使日志可直接对账"实际生效值来自 env 还是代码默认"。

    纯函数：不读文件、不抛错；仅输出行为参数，**禁止**包含任何 API key、
    密钥、账户信息（脱敏约束，有单测锁定）。

    Args:
        config: 已加载的 ``Config`` 实例（取有效值）。
        mode: 运行模式（standard / adaptive）。
        mode_source: mode 的来源（``cli`` / ``env`` / ``default``）。
        symbol_source: 交易对的来源（``cli`` / ``default``；env 存在性
            由 ``OKX_SYMBOL`` 判定，cli 覆盖时传 ``cli``）。
        env: 环境变量映射（默认 ``os.environ``；测试可注入）。

    Returns:
        单行字符串，形如::

            [配置指纹] mode=standard(default) test_mode=true(env) leverage=10(env) ...

        每项格式 ``key=value(来源)``，来源 ∈ {env, default, cli}。
    """
    source_env: Mapping[str, str] = os.environ if env is None else env

    def source_of(*env_vars: str) -> str:
        return _fingerprint_source(env_vars, source_env)

    def source_for_symbol() -> str:
        if symbol_source == "cli":
            return "cli"
        return source_of("OKX_SYMBOL")

    trading = config.trading
    exchange = config.exchange

    # 犹豫带放宽开关：与 thresholds.ADACTIVE_BUY_RELIEF_ENABLED 同源
    # （os.getenv("ADAPTIVE_BUY_RELIEF_ENABLED", "false")），此处仅复用
    # env 映射判定，不新增读取路径。
    relief_value = _fmt_bool(
        (source_env.get("ADAPTIVE_BUY_RELIEF_ENABLED") or "false").lower() == "true"
    )

    items = [
        ("mode", _clean(mode) or "unknown", mode_source),
        ("test_mode", _fmt_bool(trading.test_mode), source_of("TEST_MODE")),
        (
            "runtime",
            _clean(trading.runtime_environment) or "unknown",
            source_of("RUNTIME_ENVIRONMENT", "RUNTIME_ENV"),
        ),
        ("symbol", _clean(exchange.symbol) or "unknown", source_for_symbol()),
        ("leverage", exchange.leverage, source_of("OKX_LEVERAGE")),
        (
            "min_confidence_open",
            trading.min_confidence_open,
            source_of("MIN_CONFIDENCE_OPEN"),
        ),
        (
            "min_confidence_close",
            trading.min_confidence_close,
            source_of("MIN_CONFIDENCE_CLOSE"),
        ),
        (
            "oversold_rsi_max",
            trading.oversold_buy_rsi_max,
            source_of("OVERSOLD_BUY_RSI_MAX"),
        ),
        (
            "adaptive_buy_relief",
            relief_value,
            source_of("ADAPTIVE_BUY_RELIEF_ENABLED"),
        ),
        (
            "post_close_cooldown_minutes",
            trading.post_close_cooldown_minutes,
            source_of("POST_CLOSE_COOLDOWN_MINUTES"),
        ),
        ("cycle_minutes", trading.cycle_minutes, source_of("CYCLE_MINUTES")),
        (
            "drawdown_auto_resume",
            _fmt_bool(trading.risk_drawdown_auto_resume),
            source_of("DRAWDOWN_AUTO_RESUME"),
        ),
        (
            "drawdown_auto_resume_max_dd",
            trading.risk_drawdown_auto_resume_max_dd,
            source_of("DRAWDOWN_AUTO_RESUME_MAX_DD"),
        ),
        (
            "drawdown_auto_resume_min_hours",
            trading.risk_drawdown_auto_resume_min_hours,
            source_of("DRAWDOWN_AUTO_RESUME_MIN_HOURS"),
        ),
    ]

    body = " ".join(f"{key}={value}({src})" for key, value, src in items)
    return f"[配置指纹] {body}"


def build_startup_info(
    version: str = "unknown",
    commit: str = "unknown",
    mode: str = "unknown",
    test_mode: Optional[bool] = None,
    runtime: str = "unknown",
    symbol: str = "unknown",
    leverage: Optional[int] = None,
) -> str:
    """格式化为单行启动标识日志。

    纯函数：不抛错；字段为 ``None`` / 空串时以 ``unknown`` 兜底，确保启动期
    不因字段缺失而中断。字符串字段经单行化消毒，防止换行日志注入。

    Args:
        version: 包版本号（如 ``4.0.0``）。
        commit: git 短提交号（可为 ``unknown``）。
        mode: 运行模式（standard / adaptive）。
        test_mode: 是否测试模式（None 时输出 ``unknown``）。
        runtime: 运行环境（dev / test / staging / prod）。
        symbol: 交易对。
        leverage: 杠杆倍数。

    Returns:
        单行字符串，例如
        ``[启动] version=4.0.0 commit=abc1234 mode=adaptive test_mode=false ...``
    """
    if test_mode is None:
        test_mode_str = "unknown"
    elif test_mode:
        test_mode_str = "true"
    else:
        test_mode_str = "false"

    version_s = _clean(version) or "unknown"
    commit_clean = _clean(commit)
    # commit 额外取首个 token，确保单行（防 PATH 上 git 输出异常多行）
    commit_s = commit_clean.split()[0] if commit_clean else "unknown"
    mode_s = _clean(mode) or "unknown"
    runtime_s = _clean(runtime) or "unknown"
    symbol_s = _clean(symbol) or "unknown"

    return (
        f"[启动] version={version_s} "
        f"commit={commit_s} "
        f"mode={mode_s} "
        f"test_mode={test_mode_str} "
        f"runtime={runtime_s} "
        f"symbol={symbol_s} "
        f"leverage={leverage if leverage is not None else 'unknown'}"
    )

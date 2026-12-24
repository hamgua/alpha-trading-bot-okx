"""startup 模块单元测试。

覆盖 dream 2026-09-14-trading-loss-analysis 新增的纯函数：
- git_commit_short()：启动期取 git 短提交号，best-effort，绝不抛出。
- build_startup_info()：单行启动标识格式化，绝不抛出，含单行化消毒。

运行：.venv/bin/python -m pytest tests/unit/test_startup.py -v
"""

import re
import subprocess
from unittest.mock import MagicMock, call, patch

from alpha_trading_bot.startup import (
    build_config_fingerprint,
    build_startup_info,
    git_commit_short,
    resolve_commit,
)


# ---------------------------------------------------------------------------
# git_commit_short
# ---------------------------------------------------------------------------
def test_git_commit_short_returns_string_never_raises() -> None:
    """任意情况下返回 str 且不抛异常；非 unknown 时形似短哈希。"""
    result = git_commit_short()
    assert isinstance(result, str)
    assert result == "unknown" or re.fullmatch(r"[0-9a-f]{4,40}", result)


def test_git_commit_short_matches_head_in_git_repo() -> None:
    """本项目为 git 仓库，返回值应与 `git rev-parse --short HEAD` 一致。"""
    proc = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],
        capture_output=True,
        text=True,
        timeout=5,
    )
    expected = proc.stdout.strip()
    if proc.returncode == 0 and expected:
        assert git_commit_short() == expected
    else:
        # 非 git 环境：应优雅降级为 unknown
        assert git_commit_short() == "unknown"


def test_git_commit_short_subprocess_exception_returns_unknown() -> None:
    """subprocess 抛异常（无 git / 权限拒绝）→ unknown，不抛出。"""
    with patch(
        "alpha_trading_bot.startup.subprocess.run", side_effect=OSError("git missing")
    ):
        assert git_commit_short() == "unknown"


def test_git_commit_short_timeout_expired_returns_unknown() -> None:
    """git 卡死触发 TimeoutExpired → unknown，不抛出。"""
    with patch(
        "alpha_trading_bot.startup.subprocess.run",
        side_effect=subprocess.TimeoutExpired(cmd=["git"], timeout=5.0),
    ):
        assert git_commit_short() == "unknown"


def test_git_commit_short_nonzero_returncode_returns_unknown() -> None:
    """git 命令非 0 返回 → unknown（stdout 给非空值，隔离验证 returncode 优先）。"""
    proc = MagicMock()
    proc.returncode = 128
    proc.stdout = "abc1234"
    proc.stderr = "fatal: not a git repository"
    with patch("alpha_trading_bot.startup.subprocess.run", return_value=proc):
        assert git_commit_short() == "unknown"


def test_git_commit_short_empty_stdout_returns_unknown() -> None:
    """stdout 为空/仅空白 → unknown。"""
    proc = MagicMock()
    proc.returncode = 0
    proc.stdout = "   \n"
    with patch("alpha_trading_bot.startup.subprocess.run", return_value=proc):
        assert git_commit_short() == "unknown"


def test_git_commit_short_none_stdout_returns_unknown() -> None:
    """stdout 为 None（`or ""` 防御分支）→ unknown。"""
    proc = MagicMock()
    proc.returncode = 0
    proc.stdout = None
    with patch("alpha_trading_bot.startup.subprocess.run", return_value=proc):
        assert git_commit_short() == "unknown"


def test_git_commit_short_strips_whitespace() -> None:
    """正常输出应去除首尾空白。"""
    proc = MagicMock()
    proc.returncode = 0
    proc.stdout = "f4be915\n"
    with patch("alpha_trading_bot.startup.subprocess.run", return_value=proc):
        assert git_commit_short() == "f4be915"


def test_git_commit_short_forwards_timeout() -> None:
    """timeout 参数应透传给 subprocess.run（'不阻塞启动'的核心契约）。"""
    proc = MagicMock()
    proc.returncode = 0
    proc.stdout = "f4be915\n"
    with patch("alpha_trading_bot.startup.subprocess.run", return_value=proc) as mocked:
        git_commit_short(timeout=3.0)
        assert mocked.call_args == call(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=3.0,
        )


# ---------------------------------------------------------------------------
# build_startup_info
# ---------------------------------------------------------------------------
def test_build_startup_info_full_fields_exact() -> None:
    """全字段：精确锁定单行格式契约。"""
    out = build_startup_info(
        version="4.0.0",
        commit="f4be915",
        mode="adaptive",
        test_mode=False,
        runtime="prod",
        symbol="BTC/USDT:USDT",
        leverage=10,
    )
    assert out == (
        "[启动] version=4.0.0 commit=f4be915 mode=adaptive "
        "test_mode=false runtime=prod symbol=BTC/USDT:USDT leverage=10"
    )


def test_build_startup_info_is_single_line() -> None:
    out = build_startup_info(version="4.0.0", commit="f4be915")
    assert "\n" not in out
    assert "\r" not in out


def test_build_startup_info_sanitizes_newline_injection() -> None:
    """日志注入防护：symbol 含换行时输出仍为单行（内容压到同一行）。"""
    out = build_startup_info(symbol="BTC/USDT:USDT\nFAKE - injected line")
    assert "\n" not in out
    assert "\r" not in out
    assert "FAKE" in out


def test_build_startup_info_commit_multiline_takes_first_token() -> None:
    """commit 含多行时仅取首个 token，保证单行。"""
    out = build_startup_info(commit="f4be915\nsecond_line")
    assert "commit=f4be915" in out
    assert "second_line" not in out


def test_build_startup_info_test_mode_variants() -> None:
    """test_mode: True→true / False→false / None→unknown。"""
    assert "test_mode=true" in build_startup_info(test_mode=True)
    assert "test_mode=false" in build_startup_info(test_mode=False)
    assert "test_mode=unknown" in build_startup_info(test_mode=None)


def test_build_startup_info_none_leverage_unknown() -> None:
    assert "leverage=unknown" in build_startup_info(leverage=None)


def test_build_startup_info_zero_leverage_kept() -> None:
    """leverage=0 应保留（`is not None` 语义，非真值判断）。"""
    assert "leverage=0" in build_startup_info(leverage=0)


def test_build_startup_info_empty_string_fallback() -> None:
    """字符串字段为空串 → unknown 兜底。"""
    out = build_startup_info(version="", commit="", mode="", runtime="", symbol="")
    assert "version=unknown" in out
    assert "commit=unknown" in out
    assert "mode=unknown" in out
    assert "runtime=unknown" in out
    assert "symbol=unknown" in out


def test_build_startup_info_all_defaults_never_raises() -> None:
    """全默认参数：不抛错，unknown 兜底。"""
    out = build_startup_info()
    assert "version=unknown" in out
    assert "commit=unknown" in out
    assert "test_mode=unknown" in out
    assert "leverage=unknown" in out


def test_build_startup_info_no_secret_field_names() -> None:
    """静态约束：输出不得包含机密字段名，防未来回归。"""
    out = build_startup_info(
        version="4.0.0",
        commit="f4be915",
        mode="adaptive",
        test_mode=False,
        runtime="prod",
        symbol="BTC/USDT:USDT",
        leverage=10,
    )
    lowered = out.lower()
    assert "api_key" not in lowered
    assert "password" not in lowered
    assert "okx_secret" not in lowered


# ---------------------------------------------------------------------------
# resolve_commit (AQ-013C: 版本可溯源)
# ---------------------------------------------------------------------------
def test_resolve_commit_prefers_git_commit_env() -> None:
    """GIT_COMMIT 环境变量（构建期注入）优先于 git 仓库读取。"""
    with patch(
        "alpha_trading_bot.startup.git_commit_short", return_value="deadbee"
    ) as mocked:
        assert resolve_commit(env={"GIT_COMMIT": "abc1234"}) == "abc1234"
        mocked.assert_not_called()


def test_resolve_commit_env_unknown_falls_back_to_git() -> None:
    """GIT_COMMIT=unknown / 空串视为未注入，回落到 git 仓库读取。"""
    with patch("alpha_trading_bot.startup.git_commit_short", return_value="f4be915"):
        assert resolve_commit(env={"GIT_COMMIT": "unknown"}) == "f4be915"
        assert resolve_commit(env={"GIT_COMMIT": ""}) == "f4be915"
        assert resolve_commit(env={}) == "f4be915"


def test_resolve_commit_multiline_env_takes_first_token() -> None:
    """GIT_COMMIT 含换行注入时仅取首个 token，保证单行。"""
    assert resolve_commit(env={"GIT_COMMIT": "abc1234\nFAKE"}) == "abc1234"


def test_resolve_commit_no_git_env_does_not_raise(tmp_path) -> None:
    """无 .git 环境（cwd 非 git 仓库）且无 GIT_COMMIT → 不抛异常，降级 unknown。"""
    import os

    old_cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        result = resolve_commit(env={})
    finally:
        os.chdir(old_cwd)
    assert isinstance(result, str)
    # tmp_path 无父级 .git，git 不可用时应为 unknown（best-effort 契约）
    assert result == "unknown" or re.fullmatch(r"[0-9a-f]{4,40}", result)


def test_resolve_commit_git_missing_does_not_raise() -> None:
    """git 命令缺失（OSError）→ unknown，不抛出。"""
    with patch(
        "alpha_trading_bot.startup.subprocess.run", side_effect=OSError("git missing")
    ):
        assert resolve_commit(env={}) == "unknown"


# ---------------------------------------------------------------------------
# build_config_fingerprint (AQ-013C: 配置指纹与来源标记)
# ---------------------------------------------------------------------------
def _make_config(**overrides):
    """构造测试用 Config（默认值 + 可选覆盖），不读取任何 .env。"""
    from alpha_trading_bot.config.models import (
        Config,
        ExchangeConfig,
        TradingConfig,
    )

    exchange_kwargs = {"leverage": 5}
    trading_kwargs = {}
    for key, value in overrides.items():
        if key.startswith("exchange_"):
            exchange_kwargs[key[len("exchange_") :]] = value
        else:
            trading_kwargs[key] = value
    return Config(
        exchange=ExchangeConfig(**exchange_kwargs),
        trading=TradingConfig(**trading_kwargs),
    )


def test_fingerprint_env_overrides_marked_env() -> None:
    """env 中存在的键 → 标记 (env)；不存在的键 → 标记 (default)。"""
    config = _make_config(
        exchange_leverage=10,
        min_confidence_open=0.75,
        oversold_buy_rsi_max=25.0,
    )
    out = build_config_fingerprint(
        config,
        mode="standard",
        env={
            "OKX_LEVERAGE": "10",
            "MIN_CONFIDENCE_OPEN": "0.75",
            "OVERSOLD_BUY_RSI_MAX": "25",
        },
    )
    assert "leverage=10(env)" in out
    assert "min_confidence_open=0.75(env)" in out
    assert "oversold_rsi_max=25.0(env)" in out
    # 未覆盖项 → default
    assert "test_mode=true(default)" in out
    assert "cycle_minutes=15(default)" in out
    assert "min_confidence_close=0.7(default)" in out


def test_fingerprint_all_default_when_env_empty() -> None:
    """env 映射为空 → 所有字段标记 (default)（mode_source 显式传入除外）。"""
    out = build_config_fingerprint(_make_config(), mode="standard", env={})
    assert "(env)" not in out
    assert "leverage=5(default)" in out
    assert "mode=standard(default)" in out
    assert "adaptive_buy_relief=false(default)" in out


def test_fingerprint_relief_switch_value_follows_env() -> None:
    """犹豫带放宽开关：env=true → true(env)；缺省 → false(default)。"""
    config = _make_config()
    assert "adaptive_buy_relief=true(env)" in build_config_fingerprint(
        config, env={"ADAPTIVE_BUY_RELIEF_ENABLED": "true"}
    )
    assert "adaptive_buy_relief=false(default)" in build_config_fingerprint(
        config, env={}
    )


def test_fingerprint_runtime_accepts_either_env_name() -> None:
    """runtime 来源判定兼容 RUNTIME_ENVIRONMENT / RUNTIME_ENV 两个变量名。"""
    config = _make_config(runtime_environment="prod")
    assert "runtime=prod(env)" in build_config_fingerprint(
        config, env={"RUNTIME_ENV": "prod"}
    )
    assert "runtime=prod(env)" in build_config_fingerprint(
        config, env={"RUNTIME_ENVIRONMENT": "prod"}
    )
    assert "runtime=prod(default)" in build_config_fingerprint(config, env={})


def test_fingerprint_mode_and_symbol_cli_source() -> None:
    """--mode / --symbol 命令行覆盖 → 标记 (cli)，优先于 env 判定。"""
    out = build_config_fingerprint(
        _make_config(),
        mode="adaptive",
        mode_source="cli",
        symbol_source="cli",
        env={"BOT_MODE": "standard", "OKX_SYMBOL": "ETH/USDT:USDT"},
    )
    assert "mode=adaptive(cli)" in out
    assert "symbol=BTC/USDT:USDT(cli)" in out


def test_fingerprint_is_single_line() -> None:
    out = build_config_fingerprint(
        _make_config(exchange_symbol="BTC/USDT:USDT\nFAKE"), env={}
    )
    assert "\n" not in out
    assert "\r" not in out


def test_fingerprint_no_secrets_in_output() -> None:
    """脱敏约束：即使 config 携带密钥字段，指纹输出也不得包含任何密钥值/字段名。"""
    from alpha_trading_bot.config.models import Config, ExchangeConfig

    config = Config(
        exchange=ExchangeConfig(
            api_key="sk-SECRET-KEY-123",
            secret="secret-value-456",
            password="pwd-789",
        )
    )
    out = build_config_fingerprint(config, env={})
    lowered = out.lower()
    for forbidden in (
        "sk-SECRET-KEY-123",
        "secret-value-456",
        "pwd-789",
        "api_key",
        "secret",
        "password",
    ):
        assert forbidden not in lowered


def test_fingerprint_covers_required_fields() -> None:
    """字段覆盖契约：任务要求的全部关键项必须出现在指纹行。"""
    out = build_config_fingerprint(_make_config(), env={})
    for key in (
        "mode=",
        "test_mode=",
        "runtime=",
        "symbol=",
        "leverage=",
        "min_confidence_open=",
        "min_confidence_close=",
        "oversold_rsi_max=",
        "adaptive_buy_relief=",
        "post_close_cooldown_minutes=",
        "cycle_minutes=",
        "drawdown_auto_resume=",
        "drawdown_auto_resume_max_dd=",
        "drawdown_auto_resume_min_hours=",
    ):
        assert key in out, f"指纹缺少字段: {key}"


# ---------------------------------------------------------------------------
# 版本一致性 (AQ-013C: pyproject 为唯一事实来源)
# ---------------------------------------------------------------------------
def test_version_consistent_with_pyproject() -> None:
    """__init__.__version__ 必须与 pyproject.toml [project].version 一致。"""
    import re as _re
    from pathlib import Path

    import alpha_trading_bot

    pyproject = Path(alpha_trading_bot.__file__).parent.parent / "pyproject.toml"
    text = pyproject.read_text(encoding="utf-8")
    match = _re.search(r'^version\s*=\s*"([^"]+)"', text, _re.MULTILINE)
    assert match is not None, "pyproject.toml 未找到 version 字段"
    assert alpha_trading_bot.__version__ == match.group(1), (
        f"版本不一致: __init__.__version__={alpha_trading_bot.__version__} "
        f"pyproject={match.group(1)}"
    )

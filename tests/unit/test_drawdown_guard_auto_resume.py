"""回撤总闸自动恢复测试（2026-12-21 spec: drawdown-auto-resume）

条件式自动解锁: 停机中且回撤 ≤ auto_resume_max_drawdown 且停机时长
≥ auto_resume_min_hours → 自动清除停机闩（高水位保留，可再次上闩）。
"""

import json
import time

from alpha_trading_bot.core.drawdown_guard import DrawdownGuard


def _baseline(tmp_path):
    return json.loads((tmp_path / "drawdown_baseline.json").read_text("utf-8"))


def _trip(tmp_path, **kwargs):
    """构造已停机状态（回撤 30% 上闩），返回 guard。"""
    g = DrawdownGuard(threshold=0.30, data_dir=tmp_path, **kwargs)
    g.check(1000.0)
    s = g.check(700.0)
    assert s.halted and s.just_tripped
    return g


def _age_halt(g: DrawdownGuard, hours: float) -> None:
    """把停机时间戳前移，模拟停机已持续 hours 小时。"""
    assert g._halted_since is not None
    g._halted_since = time.time() - hours * 3600


class TestAutoResume:
    def test_auto_resume_after_recovery_and_min_hours(self, tmp_path) -> None:
        """回撤回落至 5% 且停机 ≥72h → 自动解锁，闩落盘清除。"""
        g = _trip(tmp_path, auto_resume=True, auto_resume_min_hours=72.0)
        _age_halt(g, 73.0)
        s = g.check(950.0)  # 回撤 5% ≤ 10%
        assert not s.halted and s.auto_resumed and not s.just_tripped
        assert s.high_water == 1000.0  # 高水位保留
        assert _baseline(tmp_path)["halted_since"] is None  # 已落盘

    def test_no_auto_resume_before_min_hours(self, tmp_path) -> None:
        """停机不足 72h：回撤已回落也保持停机（防抖动）。"""
        g = _trip(tmp_path, auto_resume=True, auto_resume_min_hours=72.0)
        _age_halt(g, 71.0)
        s = g.check(950.0)  # 回撤 5%
        assert s.halted and not s.auto_resumed

    def test_no_auto_resume_above_recovery_line(self, tmp_path) -> None:
        """停机 ≥72h 但回撤 15% > 10% 回落线 → 保持停机。"""
        g = _trip(
            tmp_path,
            auto_resume=True,
            auto_resume_max_drawdown=0.10,
            auto_resume_min_hours=72.0,
        )
        _age_halt(g, 100.0)
        s = g.check(850.0)  # 回撤 15%
        assert s.halted and not s.auto_resumed

    def test_auto_resume_disabled_by_default(self, tmp_path) -> None:
        """默认不自动恢复（保守语义与旧行为一致，自动恢复由配置开启）。"""
        g = _trip(tmp_path)
        _age_halt(g, 200.0)
        s = g.check(950.0)
        assert s.halted and not s.auto_resumed

    def test_retrip_after_auto_resume(self, tmp_path) -> None:
        """自动解锁后再回撤 ≥30% → 重新上闩（断路器语义不变）。"""
        g = _trip(tmp_path, auto_resume=True, auto_resume_min_hours=72.0)
        _age_halt(g, 73.0)
        s = g.check(950.0)
        assert not s.halted and s.auto_resumed
        s2 = g.check(650.0)  # 相对高水位 1000 回撤 35%
        assert s2.halted and s2.just_tripped
        assert _baseline(tmp_path)["halted_since"] is not None

    def test_auto_resume_boundary_exact_values(self, tmp_path) -> None:
        """边界: 回撤恰为 10%、停机恰为 72h → 解锁（≤ / ≥ 语义）。"""
        g = _trip(tmp_path, auto_resume=True, auto_resume_min_hours=72.0)
        _age_halt(g, 72.0)
        s = g.check(900.0)  # 回撤恰 10%
        assert not s.halted and s.auto_resumed

    def test_invalid_equity_does_not_auto_resume(self, tmp_path) -> None:
        """余额读取失败 (equity<=0) 不得触发自动恢复。"""
        g = _trip(tmp_path, auto_resume=True, auto_resume_min_hours=72.0)
        _age_halt(g, 100.0)
        s = g.check(0.0)
        assert s.skipped and s.halted and not s.auto_resumed

    def test_auto_resume_persists_across_restart(self, tmp_path) -> None:
        """自动解锁后重启：不再停机（闩已清除）。"""
        g = _trip(tmp_path, auto_resume=True, auto_resume_min_hours=72.0)
        _age_halt(g, 73.0)
        g.check(950.0)
        g2 = DrawdownGuard(threshold=0.30, auto_resume=True, data_dir=tmp_path)
        s = g2.check(950.0)
        assert not s.halted and not s.just_tripped

    def test_manual_resume_still_works(self, tmp_path) -> None:
        """RISK_RESUME 手动路径与自动恢复共存。"""
        g = _trip(tmp_path, auto_resume=True, auto_resume_min_hours=72.0)
        g2 = DrawdownGuard(
            threshold=0.30, resume=True, auto_resume=True, data_dir=tmp_path
        )
        s = g2.check(950.0)  # 停机仅 0h，自动恢复条件不满足，但手动已清闩
        assert not s.halted and not s.auto_resumed

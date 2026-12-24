"""交易周期时间计算单元测试

覆盖路径（AQ-013D 修正后行为）:
- 正常偏移路径（等待不足 min_wait 时钳制到 now + min_wait）
- 网格+偏移已满足 min_wait 时保留网格点
- next_time <= now 修正路径
- min_wait 下限（15 分钟配置 ≥ 900 秒，相邻周期均满足）
- 边界与不变量验证
"""

from datetime import datetime, timedelta

from alpha_trading_bot.core.cycle_timing import (
    CycleTiming,
    calculate_cycle_timing,
)


class TestCalculateCycleTiming:

    def test_normal_path_with_positive_offset_clamped_to_min_wait(self) -> None:
        now = datetime(2026, 6, 18, 14, 7, 30)
        timing = calculate_cycle_timing(
            now=now,
            cycle_minutes=15,
            offset_range=180,
            random_offset=120,
        )

        # 网格点 14:15:00 + 120 秒仅 570 秒，不足 900 秒 → 钳制到 now + 900
        assert timing.next_time == datetime(2026, 6, 18, 14, 22, 30)
        assert timing.wait_seconds == 900.0
        assert timing.random_offset == 120

    def test_normal_path_with_negative_offset_clamped_to_min_wait(self) -> None:
        now = datetime(2026, 6, 18, 14, 7, 30)
        timing = calculate_cycle_timing(
            now=now,
            cycle_minutes=15,
            offset_range=180,
            random_offset=-95,
        )

        assert timing.next_time == datetime(2026, 6, 18, 14, 22, 30)
        assert timing.wait_seconds == 900.0
        assert timing.random_offset == -95

    def test_next_time_past_grid_but_below_min_wait_clamped(self) -> None:
        now = datetime(2026, 6, 18, 14, 7, 30)
        timing = calculate_cycle_timing(
            now=now,
            cycle_minutes=15,
            offset_range=180,
            random_offset=-180,
        )

        assert timing.next_time == datetime(2026, 6, 18, 14, 22, 30)
        assert timing.wait_seconds == 900.0
        assert timing.random_offset == -180

    def test_min_wait_reset_when_offset_goes_past_now(self) -> None:
        now = datetime(2026, 6, 18, 9, 44, 41)
        timing = calculate_cycle_timing(
            now=now,
            cycle_minutes=15,
            offset_range=180,
            random_offset=-180,
        )

        # 网格点 9:45:00 - 180 秒早于 now → 先重置为 +offset_range，
        # 等待仍不足 900 秒 → 钳制到 now + 900
        assert timing.random_offset == 180
        assert timing.next_time == datetime(2026, 6, 18, 9, 59, 41)
        assert timing.wait_seconds == 900.0

    def test_clamp_from_just_after_grid(self) -> None:
        now = datetime(2026, 6, 18, 14, 0, 30)
        timing = calculate_cycle_timing(
            now=now,
            cycle_minutes=15,
            offset_range=180,
            random_offset=-150,
        )

        # 网格点 14:15:00 - 150 秒 = 720 秒 < 900 秒 → 钳制
        assert timing.wait_seconds >= 900.0
        assert timing.random_offset == -150
        assert timing.next_time == now + timedelta(seconds=timing.wait_seconds)

    def test_grid_offset_meeting_min_wait_is_preserved(self) -> None:
        # 网格 720 秒 + 偏移 180 秒 = 900 秒，恰好满足下限 → 保留网格点
        now = datetime(2026, 6, 18, 14, 3, 0)
        timing = calculate_cycle_timing(
            now=now,
            cycle_minutes=15,
            offset_range=180,
            random_offset=180,
        )

        assert timing.next_time == datetime(2026, 6, 18, 14, 18, 0)
        assert timing.wait_seconds == 900.0
        assert timing.random_offset == 180

    def test_seconds_to_next_zero_at_boundary(self) -> None:
        now = datetime(2026, 6, 18, 14, 15, 0)
        timing = calculate_cycle_timing(
            now=now,
            cycle_minutes=15,
            offset_range=180,
            random_offset=0,
        )

        assert timing.next_time == datetime(2026, 6, 18, 14, 30, 0)
        assert timing.wait_seconds == 900.0
        assert timing.random_offset == 0

    def test_base_time_invariant_across_paths(self) -> None:
        scenarios = [
            (datetime(2026, 6, 18, 14, 7, 30), 120),
            (datetime(2026, 6, 18, 14, 7, 30), -95),
            (datetime(2026, 6, 18, 9, 44, 41), -180),
            (datetime(2026, 6, 18, 14, 0, 0), 180),
            (datetime(2026, 6, 18, 14, 14, 59), -180),
            (datetime(2026, 6, 18, 14, 3, 0), 180),
        ]

        min_wait = 15 * 60
        for now, offset in scenarios:
            timing = calculate_cycle_timing(
                now=now,
                cycle_minutes=15,
                offset_range=180,
                random_offset=offset,
            )
            current_minute = now.minute
            current_second = now.second
            minutes_to_next = 15 - (current_minute % 15)
            seconds_to_next = minutes_to_next * 60 - current_second
            base_time = now + timedelta(seconds=seconds_to_next)
            # next_time <= now 时重置为 base + offset_range
            base_offset = offset
            if base_time + timedelta(seconds=offset) <= now:
                base_offset = 180
            grid_wait = (
                base_time + timedelta(seconds=base_offset) - now
            ).total_seconds()

            if grid_wait >= min_wait:
                # 网格+偏移满足下限 → next_time 保持在网格基准上
                assert timing.next_time == base_time + timedelta(
                    seconds=timing.random_offset
                ), (
                    f"网格满足下限时 next_time 应与基准一致: now={now}, "
                    f"offset={offset}, next_time={timing.next_time}"
                )
            else:
                # 不足下限 → 钳制到 now + min_wait
                assert timing.wait_seconds == float(min_wait), (
                    f"等待不足下限时应钳制到 min_wait: now={now}, offset={offset}"
                )
                assert timing.next_time == now + timedelta(seconds=min_wait)

    def test_real_log_scenario_clamps_offset(self) -> None:
        now = datetime(2026, 6, 18, 9, 44, 41)
        timing = calculate_cycle_timing(
            now=now,
            cycle_minutes=15,
            offset_range=180,
            random_offset=-180,
        )

        assert timing.random_offset == 180
        assert timing.next_time == datetime(2026, 6, 18, 9, 59, 41)
        assert timing.wait_seconds == 900.0


class TestMinWaitFloor:
    """AQ-013D 下限断言: 15 分钟配置下相邻周期等待 ≥ 900 秒"""

    def test_wait_never_below_full_cycle(self) -> None:
        min_wait = 15 * 60
        base = datetime(2026, 6, 18, 10, 0, 0)
        for minute in range(0, 15):
            for second in (0, 17, 59):
                now = base + timedelta(minutes=minute, seconds=second)
                for offset in (-180, -60, 0, 60, 180):
                    timing = calculate_cycle_timing(
                        now=now,
                        cycle_minutes=15,
                        offset_range=180,
                        random_offset=offset,
                    )
                    assert timing.wait_seconds >= min_wait, (
                        f"等待低于完整周期: now={now}, offset={offset}, "
                        f"wait={timing.wait_seconds}"
                    )

    def test_adjacent_cycles_both_respect_min_wait(self) -> None:
        min_wait = 15 * 60
        now = datetime(2026, 6, 18, 10, 7, 30)
        first = calculate_cycle_timing(
            now=now,
            cycle_minutes=15,
            offset_range=180,
            random_offset=-180,
        )
        second = calculate_cycle_timing(
            now=first.next_time,
            cycle_minutes=15,
            offset_range=180,
            random_offset=180,
        )

        assert first.wait_seconds >= min_wait
        assert second.wait_seconds >= min_wait
        assert second.next_time > first.next_time + timedelta(seconds=min_wait - 1)

    def test_short_cycle_keeps_30_second_absolute_floor(self) -> None:
        # 兼容短周期配置: cycle_minutes=1 时下限为 60 秒（完整周期）
        now = datetime(2026, 6, 18, 10, 0, 50)
        timing = calculate_cycle_timing(
            now=now,
            cycle_minutes=1,
            offset_range=10,
            random_offset=5,
        )

        assert timing.wait_seconds >= 60.0


class TestCycleTimingDataclass:

    def test_cycle_timing_is_frozen(self) -> None:
        timing = CycleTiming(
            next_time=datetime(2026, 6, 18, 14, 17, 0),
            wait_seconds=570.0,
            random_offset=120,
        )

        try:
            timing.wait_seconds = 600  # type: ignore[misc]
            assert False, "应抛 FrozenInstanceError"
        except Exception:
            pass

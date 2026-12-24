"""交易周期时间计算。

该模块只负责计算下一轮等待时间，不触碰调度副作用，便于回归测试锁定
15 分钟周期、随机偏移和最小等待时间的既有行为。
"""

from dataclasses import dataclass
from datetime import datetime, timedelta


@dataclass(frozen=True)
class CycleTiming:
    """下一轮交易周期时间信息。"""

    next_time: datetime
    wait_seconds: float
    random_offset: int


def calculate_cycle_timing(
    now: datetime,
    cycle_minutes: int,
    offset_range: int,
    random_offset: int,
) -> CycleTiming:
    """计算下一轮执行时间。

    等待下限为完整周期（cycle_minutes*60 秒，保留 30 秒绝对下限兼容
    短周期配置），保证"当前时刻 + min_wait 之后才进入下一周期计算"，
    消除随机偏移贴网格拉近导致的周期缩短（AQ-013D）。
    当网格+偏移不足 min_wait 时，next_time 被钳制到 now + min_wait，
    此时返回的 random_offset 为请求值而非实际生效偏移，
    实际等待时长以 wait_seconds 为准（调度日志输出该值）。
    """
    min_wait = max(30, cycle_minutes * 60)

    current_minute = now.minute
    current_second = now.second
    minutes_to_next = cycle_minutes - (current_minute % cycle_minutes)
    if minutes_to_next == cycle_minutes:
        minutes_to_next = cycle_minutes

    seconds_to_next = minutes_to_next * 60 - current_second
    base_time = now + timedelta(seconds=seconds_to_next)

    next_time = base_time + timedelta(seconds=random_offset)

    if next_time <= now:
        next_time = base_time + timedelta(seconds=offset_range)
        random_offset = offset_range

    wait_seconds = (next_time - now).total_seconds()

    if wait_seconds < min_wait:
        # 下限保护：直接钳制到 now + min_wait，不再贴回网格点，
        # 保证相邻周期等待不低于完整周期
        next_time = now + timedelta(seconds=min_wait)
        wait_seconds = float(min_wait)

    return CycleTiming(
        next_time=next_time,
        wait_seconds=wait_seconds,
        random_offset=random_offset,
    )

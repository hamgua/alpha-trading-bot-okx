"""回撤停机总闸（P1，2026-10-04 双向交易 spec）

- 权益相对持久化高水位回撤 ≥ threshold（默认 30%）→ 禁止一切新开仓；
  已持仓继续由止损管理，不受影响。
- 高水位持久化到 data/trading_state/drawdown_baseline.json（进程重启不重置，
  避免"亏损后重启重置基准"漏洞）。
- 恢复两条路径：
  1) 手动：RISK_RESUME=1 + 重启；
  2) 自动（2026-12-21 spec: drawdown-auto-resume）：停机中且回撤回落到
     auto_resume_max_drawdown 以内、停机时长 ≥ auto_resume_min_hours →
     自动清闩（高水位保留，再回撤 ≥ 阈值会重新上闩）。回落线 + 稳定期
     双条件用于防止"跌 30% → 短暂反弹即重开"的抖动。
- equity <= 0（get_balance API 失败返回 0.0）视为无效读取，跳过本轮检查。
"""

import json
import logging
import math
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional

from .state_persistence import resolve_state_data_dir

logger = logging.getLogger(__name__)

BASELINE_FILENAME = "drawdown_baseline.json"


@dataclass
class DrawdownStatus:
    """单轮回撤检查结果"""

    halted: bool  # True = 禁止新开仓
    drawdown: float  # 当前回撤（相对高水位，0-1）
    high_water: float  # 当前高水位
    just_tripped: bool  # 本轮刚触发停机
    skipped: bool  # equity<=0，本轮检查被跳过
    auto_resumed: bool = False  # 本轮刚自动解除停机闩（2026-12-21）


class DrawdownGuard:
    """30% 回撤停机总闸（纯本地状态，无网络 IO）。"""

    # 类型声明置于类级：由 _load() 统一初始化（mypy 成员收窄会误判启动分支不可达）
    _high_water: float
    _halted_since: Optional[float]

    def __init__(
        self,
        threshold: float = 0.30,
        resume: bool = False,
        auto_resume: bool = False,
        auto_resume_max_drawdown: float = 0.10,
        auto_resume_min_hours: float = 72.0,
        data_dir: Optional[Path] = None,
    ) -> None:
        self._threshold = threshold
        # 条件式自动恢复（2026-12-21 spec）: 停机中回撤回落至回落线以内
        # 且停机满稳定期 → 自动清闩。默认关闭，由配置显式开启。
        self._auto_resume = auto_resume
        self._auto_resume_max_drawdown = auto_resume_max_drawdown
        self._auto_resume_min_hours = auto_resume_min_hours
        self._file = resolve_state_data_dir(data_dir) / BASELINE_FILENAME
        self._load()
        self._last_equity: Optional[float] = None
        self._last_drawdown: Optional[float] = None
        self._equity_valid = False
        if resume:
            if self._halted_since is not None:
                logger.warning(
                    "[风控总闸] RISK_RESUME=1 手动恢复，清除停机状态（高水位 %.2f 保留）",
                    self._high_water,
                )
                # 闩清除仅内存生效，随下次 check() 落盘；若构造后未 check 即退出，
                # 磁盘仍保留停机闩，下次非 resume 启动会重新停机（风险保守方向）
                self._halted_since = None
        elif self._halted_since is not None:
            recovery_hint = (
                "自动恢复条件: 回撤 ≤ %.0f%% 且停机 ≥ %.0f 小时"
                % (self._auto_resume_max_drawdown * 100, self._auto_resume_min_hours)
                if self._auto_resume
                else "恢复需 RISK_RESUME=1 + 重启"
            )
            logger.warning(
                "[风控总闸] 从上次运行恢复停机状态（触发于 %s），新开仓继续禁止；%s",
                time.strftime("%Y-%m-%d %H:%M", time.localtime(self._halted_since)),
                recovery_hint,
            )

    def check(self, equity: float) -> DrawdownStatus:
        """用最新权益检查回撤状态（每个交易周期调用一次）。"""
        if not math.isfinite(equity) or equity <= 0:
            self._equity_valid = False
            # API 失败时不更新基准，非有限输入不得污染持久化高水位。
            return DrawdownStatus(
                halted=self._halted_since is not None,
                drawdown=0.0,
                high_water=self._high_water,
                just_tripped=False,
                skipped=True,
            )
        if self._high_water <= 0:
            self._high_water = equity
        else:
            self._high_water = max(self._high_water, equity)
        drawdown = (self._high_water - equity) / self._high_water
        self._last_equity = equity
        self._last_drawdown = drawdown
        self._equity_valid = True
        # 条件式自动恢复（2026-12-21 spec）: 停机中 + 回撤回落到回落线以内
        # + 停机满稳定期 → 自动清闩。回落线 (< 停机阈值 30%) 保证"收复大部分
        # 失地"才放行; 稳定期防止 V 型短暂反弹立即重开。清闩后照常走下方
        # 上闩判定: 若回撤仍 ≥ 阈值会立即重新停机（断路器语义）。
        auto_resumed = False
        if (
            self._halted_since is not None
            and self._auto_resume
            and drawdown <= self._auto_resume_max_drawdown
            and (time.time() - self._halted_since) >= self._auto_resume_min_hours * 3600
        ):
            logger.warning(
                "[风控总闸] AUTO-RESUME: 回撤 %.1f%% ≤ %.0f%% 且停机已 ≥ %.0f 小时，"
                "自动解除停机（高水位 %.2f 保留；再回撤 ≥ %.0f%% 将重新停机）",
                drawdown * 100,
                self._auto_resume_max_drawdown * 100,
                self._auto_resume_min_hours,
                self._high_water,
                self._threshold * 100,
            )
            self._halted_since = None
            auto_resumed = True
        just_tripped = False
        if self._halted_since is None and drawdown >= self._threshold:
            self._halted_since = time.time()
            just_tripped = True
            logger.warning(
                "[风控总闸] OPEN: 回撤 %.1f%% ≥ 阈值 %.0f%%，禁止新开仓"
                "（高水位 %.2f → 当前权益 %.2f）；%s",
                drawdown * 100,
                self._threshold * 100,
                self._high_water,
                equity,
                (
                    "自动恢复条件: 回撤 ≤ %.0f%% 且停机 ≥ %.0f 小时"
                    % (
                        self._auto_resume_max_drawdown * 100,
                        self._auto_resume_min_hours,
                    )
                    if self._auto_resume
                    else "恢复需 RISK_RESUME=1 + 重启"
                ),
            )
        self._save()
        return DrawdownStatus(
            halted=self._halted_since is not None,
            drawdown=drawdown,
            high_water=self._high_water,
            just_tripped=just_tripped,
            skipped=False,
            auto_resumed=auto_resumed,
        )

    def diagnostics(self) -> Dict[str, Any]:
        """返回只读诊断，区分当前回撤和历史触发后保留的停机锁。"""
        halted = self._halted_since is not None
        return {
            "halted": halted,
            "reason": "latched_drawdown_halt" if halted else "active",
            "high_water": self._high_water,
            "equity": self._last_equity,
            "equity_valid": self._equity_valid,
            "drawdown": self._last_drawdown,
            "threshold": self._threshold,
            "halted_since": self._halted_since,
            "resume_required": halted,
        }

    def snapshot(self) -> DrawdownStatus:
        """返回当前状态（无新权益读取；余额获取失败时 fail-closed 兜底）。

        语义镜像 check(equity<=0) 的跳过路径：保留既有 latch，
        drawdown/high_water 不刷新，skipped=True。
        """
        return DrawdownStatus(
            halted=self._halted_since is not None,
            drawdown=0.0,
            high_water=self._high_water,
            just_tripped=False,
            skipped=True,
        )

    # ---- 持久化 ----

    def _load(self) -> None:
        # 先落干净默认值：文件缺失时不依赖异常分支
        self._high_water = 0.0
        self._halted_since = None
        try:
            if self._file.exists():
                raw = self._file.read_text(encoding="utf-8")
                data = json.loads(raw)
                if not isinstance(data, dict):
                    raise ValueError("baseline 形状错误")
                self._high_water = float(data.get("high_water", 0.0))
                halted = data.get("halted_since")
                self._halted_since = float(halted) if halted else None
        except (ValueError, TypeError, OSError) as e:
            # 文件损坏/半写：以干净状态启动（Review Focus #2）
            logger.warning("[风控总闸] 基准文件读取失败，以干净高水位启动: %s", e)
            self._high_water = 0.0
            self._halted_since = None

    def _save(self) -> None:
        try:
            self._file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._file.with_suffix(".tmp")
            tmp.write_text(
                json.dumps(
                    {
                        "high_water": self._high_water,
                        "halted_since": self._halted_since,
                        "updated_at": time.time(),
                    }
                ),
                encoding="utf-8",
            )
            os.replace(tmp, self._file)  # 原子替换，避免半写
        except OSError as e:
            logger.warning("[风控总闸] 基准文件写入失败（不影响本轮判定）: %s", e)

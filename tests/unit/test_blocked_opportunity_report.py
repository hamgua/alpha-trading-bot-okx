"""被门禁阻断的方向信号影子收益报告。"""

from scripts.decision_journal_report import blocked_opportunity_rows


def test_blocked_report_uses_directional_return_and_excludes_errors() -> None:
    rows = blocked_opportunity_rows(
        [
            {
                "final": "BUY",
                "execution": {"action": "blocked_confidence"},
                "forward_return_4h": 0.02,
            },
            {
                "final": "SHORT",
                "execution": {"action": "blocked_drawdown"},
                "forward_return_4h": -0.03,
            },
            {
                "final": "BUY",
                "execution": {"action": "error"},
                "forward_return_4h": 0.99,
            },
            {"final": "HOLD", "execution": {"action": "blocked_confidence"}},
        ]
    )
    assert len(rows) == 2
    assert rows[0]["avg_fwd_4h"] == 0.02
    assert rows[1]["avg_fwd_4h"] == 0.03
    assert all(row["win_rate_4h"] == 1 for row in rows)

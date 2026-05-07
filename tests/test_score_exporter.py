"""Tests for advisory/reports/score_exporter.py"""
import pytest
from pathlib import Path

from advisory.reports.score_exporter import ScoreExporter, STRATEGY_ABBR
from advisory.scorers.base_scorer import ScorerResult


def _make_result(score=50, signal="NEUTRAL", confidence=0.5,
                 entry=None, sl=None, tp=None, reason="test"):
    return ScorerResult(
        symbol="TEST", strategy="test",
        score=score, signal=signal, confidence=confidence,
        entry_price=entry, stop_loss=sl, take_profit=tp, reason=reason,
    )


class TestScoreExporter:

    def test_export_daily_creates_csv(self, tmp_path):
        exporter = ScoreExporter(output_dir=str(tmp_path))
        all_scores = {
            "AAPL": {
                "trend_momentum": _make_result(80, "BUY", 0.8),
                "mean_reversion": _make_result(30, "NEUTRAL"),
            },
            "MSFT": {
                "trend_momentum": _make_result(60, "NEUTRAL"),
                "fundamental_tech": _make_result(70, "BUY", 0.7),
            },
        }
        candidates = [
            {"symbol": "AAPL", "composite_score": 70, "primary_signal": "BUY",
             "label": "强烈推荐", "entry_price": 175, "stop_loss": 165,
             "take_profit": 195, "conflict": False},
        ]
        sector_map = {"AAPL": "technology", "MSFT": "technology"}
        weights = {"trend_momentum": 0.3, "mean_reversion": 0.2, "fundamental_tech": 0.25}

        path = exporter.export_daily("2026-03-23", all_scores, candidates, sector_map, weights)
        assert Path(path).exists()

        import pandas as pd
        df = pd.read_csv(path)
        assert len(df) == 2
        assert "TM_score" in df.columns
        assert "composite" in df.columns
        # 检查数据存在且列正确
        assert set(df["symbol"]) == {"AAPL", "MSFT"}
        aapl_row = df[df["symbol"] == "AAPL"].iloc[0]
        assert aapl_row["TM_score"] == 80
        assert aapl_row["label"] == "强烈推荐"

    def test_export_daily_empty_scores(self, tmp_path):
        exporter = ScoreExporter(output_dir=str(tmp_path))
        path = exporter.export_daily("2026-03-23", {}, [], {})
        assert Path(path).exists()
        # 空文件只有 header 或完全空
        content = Path(path).read_text()
        assert content.strip() == "" or "\n" in content  # 空或只有header

    def test_export_from_db(self, tmp_path):
        from advisory.portfolio.portfolio_db import PortfolioDB
        db = PortfolioDB(str(tmp_path / "test.db"))
        db.upsert_daily_score("2026-03-23", "AAPL", "trend_momentum",
                              80, "BUY", 175, 165, 195, 0.8, "test")
        db.upsert_daily_score("2026-03-23", "AAPL", "mean_reversion",
                              40, "NEUTRAL", None, None, None, 0.4, "test")
        db.upsert_daily_score("2026-03-23", "MSFT", "fundamental_tech",
                              70, "BUY", 400, 380, 440, 0.7, "test")

        exporter = ScoreExporter(output_dir=str(tmp_path))
        path = exporter.export_from_db(db, "2026-03-23", {"AAPL": "tech", "MSFT": "tech"})
        assert Path(path).exists()

        import pandas as pd
        df = pd.read_csv(path)
        assert len(df) == 2
        assert "TM_score" in df.columns
        db.close()

    def test_export_from_db_no_data(self, tmp_path):
        from advisory.portfolio.portfolio_db import PortfolioDB
        db = PortfolioDB(str(tmp_path / "test.db"))
        exporter = ScoreExporter(output_dir=str(tmp_path))
        path = exporter.export_from_db(db, "2026-01-01")
        assert path == ""
        db.close()

    def test_csv_columns_complete(self, tmp_path):
        """CSV 应包含所有 4 策略列"""
        exporter = ScoreExporter(output_dir=str(tmp_path))
        all_scores = {
            "AAPL": {
                "trend_momentum": _make_result(80, "BUY"),
                "high52w_breakout": _make_result(60, "NEUTRAL"),
                "mean_reversion": _make_result(40, "NEUTRAL"),
                "fundamental_tech": _make_result(70, "BUY"),
            },
        }
        path = exporter.export_daily("2026-03-23", all_scores, [], {"AAPL": "tech"})
        import pandas as pd
        df = pd.read_csv(path)
        for abbr in STRATEGY_ABBR.values():
            assert f"{abbr}_score" in df.columns
            assert f"{abbr}_signal" in df.columns

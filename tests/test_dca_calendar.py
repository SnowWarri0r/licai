"""定投日历: 海外市场基金在国内假期不扣款(国内渠道不受理), 当地休市也不扣。"""
from datetime import date

from services import dca as D


def test_qdii_skips_cn_holiday_even_if_us_open():
    # 2026-10-01~07 国庆, 美股照常开市; 2026-09-25 中秋
    for d in ("2026-09-25", "2026-10-01", "2026-10-07"):
        assert not D._is_market_trading_day(date.fromisoformat(d), "US")


def test_qdii_skips_us_holiday():
    # 2026-11-26 感恩节美股休市, 国内是工作日
    assert not D._is_market_trading_day(date(2026, 11, 26), "US")
    assert D._is_market_trading_day(date(2026, 11, 26), "CN")


def test_normal_day_both_open():
    assert D._is_market_trading_day(date(2026, 10, 9), "US")
    assert D._is_market_trading_day(date(2026, 10, 9), "CN")

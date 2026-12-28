import os
import tempfile
import unittest
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock, patch

with patch.dict(os.environ, {"LITELLM_LOCAL_MODEL_COST_MAP": "True"}):
    from trendradar.__main__ import NewsAnalyzer
    from trendradar.economic_calendar import _fed_range, _fed_release_time, nbs_calendar
    from trendradar.finance_brief import BriefHistory
    from trendradar.finance_sources import BRENT, WTI, dividend_announcements, oil_prices, oil_snapshot, quote_item


TODAY = date(2026, 11, 10)


class BriefHistoryTests(unittest.TestCase):
    def test_search_excludes_delivered_items_and_keeps_new_figures(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "brief.json"
            old = {"title": "电池材料报价上涨2%", "url": "https://example.com/battery"}
            updated = {**old, "title": "电池材料报价上涨3%"}
            history = BriefHistory(TODAY, path)
            history.record([{"titles": [old]}], [], None)
            groups = [{"titles": [old, updated]}, {"titles": [updated]}]
            self.assertEqual(BriefHistory(TODAY, path).keep_search_groups(groups),
                             [{"titles": [updated], "count": 1}])

    def test_delivery_history_preserves_new_numbers_and_confirmed_updates(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "brief.json"
            first = BriefHistory(TODAY, path)
            title = "中国10年期国债收益率升至1.59%"
            article = {"title": title, "url": "https://example.com/news?utm_source=first"}
            self.assertTrue(first.keep_news(**article))
            self.assertFalse(first.keep_news(title + " - Reuters", "https://other.example.com/article"))
            self.assertTrue(BriefHistory(TODAY, path).keep_news(**article))
            first.record([{"titles": [article]}], [], None)

            second = BriefHistory(TODAY, path)
            self.assertFalse(second.keep_news(title, "https://example.com/news?utm_medium=repeat"))
            self.assertTrue(second.keep_news("中国10年期国债收益率升至1.61%", article["url"]))
            self.assertTrue(second.keep_news("官方确认" + title, article["url"]))
            self.assertTrue(BriefHistory(TODAY + timedelta(days=4), path).keep_news(**article))

    def test_announcement_is_deduplicated_after_success(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "brief.json"
            announcement = {"title": "中国海油业绩公告", "url": "https://example.com/document.pdf"}
            section = {"id": "watchlist-announcements", "items": [announcement]}
            history = BriefHistory(TODAY, path)
            self.assertEqual(history.keep_official(section["id"], [announcement]), [announcement])
            history.record([], [], {"platforms": [section]})
            self.assertEqual(BriefHistory(TODAY, path).keep_official(section["id"], [announcement]), [])

    def test_headlineless_brief_records_events_only_when_dingtalk_succeeds(self):
        analyzer = NewsAnalyzer.__new__(NewsAnalyzer)
        analyzer.ctx = Mock()
        analyzer.ctx.config = {
            "FINANCE_BRIEF": {"enabled": True},
            "ENABLE_CRAWLER": True,
            "ENABLE_NOTIFICATION": True, "AI_ANALYSIS": {"ENABLED": False},
            "SHOW_VERSION_UPDATE": False,
        }
        analyzer.ctx.prepare_report.return_value = {}
        analyzer.ctx.platform_ids = []
        analyzer.ctx.get_time.return_value = datetime(2026, 11, 10, 11)
        analyzer.ctx.format_date.return_value = TODAY.isoformat()
        analyzer.ctx.create_scheduler.return_value.already_executed.return_value = False
        analyzer._has_notification_configured = Mock(return_value=True)
        analyzer._has_valid_content = Mock(return_value=False)
        analyzer.proxy_url = None
        analyzer.frequency_file = None
        analyzer._hotlist_total_count = analyzer._rss_matched_count = analyzer._rss_total_count = 0
        analyzer._rss_source_total = analyzer._rss_source_failed = 0
        analyzer._search_matched_count = analyzer._search_total_count = 0
        analyzer._search_topic_total = analyzer._search_topic_failed = analyzer._search_new_count = 0
        schedule = Mock(push=True, period_key="midday", period_name="盘中简报", once_push=True)
        standalone = {"platforms": [{"id": "macro-quotes", "items": [{"title": "指数行情"}]}]}
        dispatch = analyzer.ctx.create_notification_dispatcher.return_value.dispatch_all
        dispatch.side_effect = [{"dingtalk": False}, {"dingtalk": True}]
        with patch("trendradar.__main__.BriefHistory") as history:
            analyzer._send_notification_if_needed([], "盘中简报", "daily", schedule=schedule, standalone_data=standalone)
            history.return_value.record.assert_not_called()
            analyzer._send_notification_if_needed([], "盘中简报", "daily", schedule=schedule, standalone_data=standalone)
            history.return_value.record.assert_called_once_with([], None, standalone)


class FinanceSourceTests(unittest.TestCase):
    def test_dividend_links_stages_and_disclosure_dates(self):
        def stock(code, title, attachment):
            return {"secCode": code, "secName": "示例", "announcementTitle": title, "adjunctUrl": attachment}

        rows = [
            stock("600001", "权益分派实施公告", "finalpage/2026-11-10/1.PDF"),
            stock("600002", "权益分派实施更正公告", "finalpage/2026-11-09/2.pdf"),
            stock("000001", "年度利润分配预案", "finalpage/2026-11-08/3.pdf"),
            stock("600003", "权益分派实施公告", "finalpage/2026-11-07/4.pdf"),
            stock("600004", "权益分派实施公告", "finalpage/2026-11-11/5.pdf"),
            stock("600005", "权益分派实施公告", "https://example.com/6.pdf"),
            stock("510001", "权益分派实施公告", "finalpage/2026-11-10/7.pdf"),
        ]
        response = Mock()
        response.json.return_value = {"announcements": rows + rows}
        with patch("trendradar.finance_sources.requests.post", return_value=response):
            items = dividend_announcements(TODAY)
        self.assertEqual(len(items), 3)
        self.assertIn("【实施公告】", items[0]["title"])
        self.assertIn("【方案变动】", items[1]["title"])
        self.assertIn("【预案】", items[2]["title"])
        self.assertTrue(items[0]["url"].startswith("https://static.cninfo.com.cn/"))

    def test_eia_blank_holiday_is_not_a_zero_or_shifted_day(self):
        body = """<table><tr><td>2026 Nov- 2 to Nov- 6</td>
                  <td>100.06</td><td></td><td>99.64</td><td></td><td></td></tr></table>"""
        with patch("trendradar.finance_sources.get_text", return_value=body):
            rows = oil_prices("https://example.com", TODAY)
        self.assertEqual(rows, [(date(2026, 11, 2), Decimal("100.06")), (date(2026, 11, 4), Decimal("99.64"))])
        item = quote_item("WTI", "https://example.com", TODAY, rows)
        self.assertIn("2026-11-04", item["title"])
        self.assertIn("-0.42 美元/桶", item["title"])

    def test_fred_backup_only_returns_finite_dated_prices_for_requested_grade(self):
        data = "observation_date,DCOILBRENTEU\n2026-11-03,80\n2026-11-04,81.25\n2026-11-05,.\n2026-11-06,NaN\n2026-11-11,95\n"
        with patch("trendradar.finance_sources.get_text", side_effect=[OSError(), data]):
            source, rows = oil_snapshot(BRENT, TODAY)
        self.assertEqual(source, "https://fred.stlouisfed.org/series/DCOILBRENTEU")
        item = quote_item("布伦特", source, TODAY, rows)
        self.assertIn("81.25 美元/桶", item["title"])
        self.assertIn("距今 6 天", item["title"])
        self.assertIn("+1.25 美元/桶", item["title"])
        with patch("trendradar.finance_sources.get_text", side_effect=[OSError(), data, OSError()]):
            with self.assertRaises(ValueError):
                oil_snapshot(WTI, TODAY)

    def test_oil_mirror_only_used_when_official_data_unavailable(self):
        data = "Date,Price\n2026-11-03,45.6\n2026-11-04,43.2\n"
        for product, grade in ((BRENT, "brent"), (WTI, "wti")):
            with patch("trendradar.finance_sources.get_text", side_effect=[OSError(), TimeoutError(), data]) as get:
                link, rows = oil_snapshot(product, TODAY)
                self.assertTrue(get.call_args.args[0].endswith(f"/{grade}-daily.csv"))
                self.assertTrue(link.endswith(f"/{grade}-daily.csv"))
                item = quote_item(grade, link, TODAY, rows)
                self.assertIn("43.20 美元/桶", item["title"])
                self.assertIn("EIA 历史镜像", item["title"])
        with patch("trendradar.finance_sources.get_text", side_effect=[OSError(), OSError(), "Date,Price\n2025-11-04,98\n"]):
            with self.assertRaises(ValueError):
                oil_snapshot(WTI, TODAY)

    def test_oil_uses_newer_source_and_keeps_eia_when_backup_fails(self):
        old = [(date(2026, 11, 3), Decimal("72"))]
        data = "observation_date,DCOILWTICO\n2026-11-05,73.5\n"
        with patch("trendradar.finance_sources.oil_prices", return_value=old):
            with patch("trendradar.finance_sources.get_text", return_value=data):
                link, rows = oil_snapshot(WTI, TODAY)
                self.assertTrue(link.endswith("/DCOILWTICO"))
                self.assertEqual(rows, [(date(2026, 11, 5), Decimal("73.5"))])
            with patch("trendradar.finance_sources.get_text", side_effect=OSError()):
                self.assertEqual(oil_snapshot(WTI, TODAY), (WTI, old))
        recent = [(TODAY, Decimal("75"))]
        with patch("trendradar.finance_sources.oil_prices", return_value=recent):
            with patch("trendradar.finance_sources.get_text") as backup:
                self.assertEqual(oil_snapshot(WTI, TODAY), (WTI, recent))
                backup.assert_not_called()

    def test_yield_changes_use_basis_points(self):
        item = quote_item("中债", "https://example.com", TODAY, [
            (TODAY, Decimal("1.5965")), (TODAY - timedelta(days=1), Decimal("1.5874"))
        ], yield_rate=True)
        self.assertIn("1.5965%", item["title"])
        self.assertIn("+0.9 基点", item["title"])

    def test_cpi_result_prefers_complete_title_and_uses_prior_release(self):
        slots = "<td>……</td>" * 10 + "<td>9/一</td><td>9/三</td>"
        schedule = f"2026年国家统计局主要统计信息发布日程表<table><tr><td>5</td><td>居民消费价格指数月度报告</td>{slots}</tr></table>"
        latest = """<a href="./202611/t20261109_10.html">2026年10月份居民消费价格同比上涨0.7%</a>
                    <a href="./202611/t20261109_10.html">2026年10月份居民消费价格同比上...</a>"""
        previous = '<a href="./202610/t20261014_9.html">2026年9月份居民消费价格同比上涨0.9%</a>'
        with patch("trendradar.economic_calendar.get_text", side_effect=[schedule, latest, previous]):
            upcoming, results = nbs_calendar(TODAY, "morning")
        self.assertEqual(upcoming, [])
        self.assertIn("实际 0.7%，前值 0.9%", results[0]["title"])

    def test_fomc_fractions_and_day_rollover(self):
        with patch("trendradar.economic_calendar.get_text", return_value=(
            "The Committee decided to raise the target range for the federal funds rate "
            "by 1/4 percentage point to 3-3/4 to 4 percent."
        )):
            self.assertEqual(_fed_range("https://example.com"), "3.75–4%")
        self.assertEqual(_fed_release_time(date(2026, 12, 9)).isoformat(), "2026-12-10T03:00:00+08:00")

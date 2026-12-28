import unittest
from unittest.mock import Mock, patch

import requests

from trendradar.crawler.rss.fetcher import RSSFeedConfig, RSSFetcher, _retry_delay


def limited(seconds):
    response = requests.Response()
    response.status_code = 429
    response.headers["Retry-After"] = seconds
    return response


class FinanceRSSTests(unittest.TestCase):
    def setUp(self):
        primary = RSSFeedConfig("index", "国际索引", "https://index.example.org/news")
        backup = RSSFeedConfig("other", "备用媒体", "https://other.example.org/rss", fallback_for=("index",))
        self.fetcher = RSSFetcher([backup, primary], request_interval=0)
        self.ok = Mock(text="<rss version='2.0'><channel><title>Test</title><item>"
                            "<title>Energy</title><link>https://other.example.org/1</link>"
                            "</item></channel></rss>")

    @patch("trendradar.crawler.rss.fetcher.time.sleep")
    def test_short_wait_retries_once_without_using_backup(self, sleep):
        with patch.object(self.fetcher.session, "get", side_effect=[limited("3"), self.ok]) as get:
            data = self.fetcher.fetch_all()
        self.assertEqual(get.call_count, 2)
        sleep.assert_called_once_with(3)
        self.assertEqual(list(data.items), ["index"])

    @patch("trendradar.crawler.rss.fetcher.time.sleep")
    def test_long_wait_uses_actual_backup_attribution(self, sleep):
        with patch.object(self.fetcher.session, "get", side_effect=[limited("120"), self.ok]) as get:
            data = self.fetcher.fetch_all()
        self.assertEqual(get.call_count, 2)
        self.assertEqual(data.failed_ids, ["index"])
        self.assertEqual(data.items["other"][0].feed_name, "备用媒体")
        self.assertEqual(sleep.call_args.args[0], 0)

    def test_retry_after_http_date(self):
        with patch("trendradar.crawler.rss.fetcher.time.time", return_value=0):
            self.assertEqual(_retry_delay("Thu, 01 Jan 1970 00:00:04 GMT"), 4)

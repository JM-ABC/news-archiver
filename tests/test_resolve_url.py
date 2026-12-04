import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kakao_notify as k

G = "https://news.google.com/rss/articles/" + "A" * 150 + "?oc=5"


class ResolveUrlTest(unittest.TestCase):
    def setUp(self):
        k._resolved_urls.clear()

    def test_success(self):
        with mock.patch.object(k, "_decode_google_url", return_value="https://a.kr/1"):
            self.assertEqual(k.resolve_url(G), "https://a.kr/1")

    def test_failure_keeps_url_and_is_not_retried(self):
        with mock.patch.object(k, "_decode_google_url", side_effect=OSError) as d:
            self.assertEqual([k.resolve_url(G), k.resolve_url(G)], [G, G])
            self.assertEqual(d.call_count, 1)

    def test_bad_result_keeps_url(self):
        for bad in (None, "javascript:x", "https://a.kr/1\nhi", "https://a.kr/" + "x" * 300):
            k._resolved_urls.clear()
            with mock.patch.object(k, "_decode_google_url", return_value=bad):
                self.assertEqual(k.resolve_url(G), G)

    def test_other_url_untouched(self):
        with mock.patch.object(k, "_decode_google_url") as d:
            self.assertEqual(k.resolve_url("https://a.kr/1"), "https://a.kr/1")
            d.assert_not_called()

    def test_429_retried_once(self):
        busy, ok = mock.Mock(status_code=429), mock.Mock(status_code=200, text="ok")
        with mock.patch.object(k.requests, "request", side_effect=[busy, ok]), mock.patch.object(k.time, "sleep"):
            self.assertEqual(k._google_request("GET", "https://x"), "ok")


if __name__ == "__main__":
    unittest.main()

import unittest
from unittest.mock import Mock

from liff import auth


def reply(status=200, **data):
    response = Mock(status_code=status)
    response.json.return_value = data
    return response


class VerifyIdToken(unittest.TestCase):
    def setUp(self):
        auth._cache.clear()
        self.now = 1_000_000

    def verify(self, post, token="tok", channel="123"):
        return auth.verify_id_token(token, channel, post=post, clock=lambda: self.now)

    def test_returns_sub_and_caches(self):
        post = Mock(return_value=reply(sub="U1", aud="123", iss=auth.ISSUER, exp=self.now + 3600))
        self.assertEqual(self.verify(post), "U1")
        self.assertEqual(self.verify(post), "U1")
        post.assert_called_once()
        self.assertEqual(post.call_args.kwargs["data"], {"id_token": "tok", "client_id": "123"})

    def test_rejects_wrong_audience_issuer_or_expired(self):
        for data in (
            dict(sub="U1", aud="999", iss=auth.ISSUER, exp=self.now + 60),
            dict(sub="U1", aud="123", iss="https://evil", exp=self.now + 60),
            dict(sub="U1", aud="123", iss=auth.ISSUER, exp=self.now - 1),
            dict(aud="123", iss=auth.ISSUER, exp=self.now + 60),
        ):
            auth._cache.clear()
            with self.assertRaises(auth.LiffAuthError):
                self.verify(Mock(return_value=reply(**data)))

    def test_rejects_line_error_missing_token_and_unconfigured(self):
        with self.assertRaises(auth.LiffAuthError):
            self.verify(Mock(return_value=reply(400, error="invalid_request")))
        post = Mock()
        for token, channel in (("", "123"), ("tok", ""), ("x" * 5000, "123")):
            with self.assertRaises(auth.LiffAuthError):
                self.verify(post, token, channel)
        post.assert_not_called()

    def test_cache_expires(self):
        post = Mock(return_value=reply(sub="U1", aud="123", iss=auth.ISSUER, exp=self.now + 60))
        self.verify(post)
        self.now += 61
        post.return_value = reply(sub="U1", aud="123", iss=auth.ISSUER, exp=self.now + 60)
        self.verify(post)
        self.assertEqual(post.call_count, 2)


if __name__ == "__main__":
    unittest.main()

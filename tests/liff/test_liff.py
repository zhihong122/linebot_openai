import os
import unittest
from unittest.mock import MagicMock, patch

from flask import Flask

import liff
from liff import TokenError, register_liff, verify_id_token


class FakeResponse:
    def __init__(self, status, payload):
        self.status_code = status
        self._payload = payload

    def json(self):
        return self._payload


class VerifyTokenTest(unittest.TestCase):
    def test_valid_token(self):
        post = MagicMock(return_value=FakeResponse(200, {"sub": "Utest", "aud": "1234567890", "email": "a@example.com"}))
        self.assertEqual(verify_id_token("tok", "1234567890", post=post), ("Utest", "a@example.com"))
        self.assertEqual(post.call_args.kwargs["data"], {"id_token": "tok", "client_id": "1234567890"})

    def test_rejected_by_line(self):
        post = MagicMock(return_value=FakeResponse(400, {"error": "invalid_request"}))
        with self.assertRaises(TokenError):
            verify_id_token("tok", "1234567890", post=post)

    def test_wrong_audience(self):
        post = MagicMock(return_value=FakeResponse(200, {"sub": "Utest", "aud": "999"}))
        with self.assertRaises(TokenError):
            verify_id_token("tok", "1234567890", post=post)

    def test_missing_token(self):
        with self.assertRaises(TokenError):
            verify_id_token("", "1234567890", post=MagicMock())


class RoutesTest(unittest.TestCase):
    def setUp(self):
        self.cursor = MagicMock()
        connection = MagicMock()
        connection.cursor.return_value.__enter__.return_value = self.cursor
        self.verify = MagicMock(return_value=("Utest", "a@example.com"))
        app = Flask(__name__)
        register_liff(app, lambda: connection, verify=self.verify)
        self.client = app.test_client()

    def post(self, body):
        return self.client.post("/liff/api/email-consent", json=body)

    def test_page_injects_only_valid_liff_id(self):
        with patch.dict(os.environ, {"LIFF_ID": "2013290716-AbCdEfGh"}):
            res = self.client.get("/liff/")
        self.assertEqual(res.status_code, 200)
        self.assertIn(b'data-liff-id="2013290716-AbCdEfGh"', res.data)
        self.assertIn("Content-Security-Policy", res.headers)
        with patch.dict(os.environ, {"LIFF_ID": '"><script>x</script>'}):
            res = self.client.get("/liff/email-consent")
        self.assertIn(b'data-liff-id=""', res.data)

    def test_static_whitelist(self):
        self.assertEqual(self.client.get("/liff/static/logo.png").status_code, 200)
        self.assertEqual(self.client.get("/liff/static/../__init__.py").status_code, 404)
        self.assertEqual(self.client.get("/liff/static/privacy.html").status_code, 404)

    def test_unauthorized_without_valid_token(self):
        self.verify.side_effect = TokenError("invalid token")
        res = self.post({"action": "status", "idToken": "bad"})
        self.assertEqual(res.status_code, 401)
        self.cursor.execute.assert_not_called()

    def test_user_id_comes_from_token_not_body(self):
        self.post({"action": "agree", "idToken": "tok", "userId": "Uattacker"})
        insert = [c for c in self.cursor.execute.call_args_list if "INSERT" in c.args[0]][0]
        self.assertEqual(insert.args[1], ("Utest", "a@example.com"))

    def test_agree_without_email_scope(self):
        self.verify.return_value = ("Utest", None)
        self.assertEqual(self.post({"action": "agree", "idToken": "tok"}).status_code, 409)

    def test_withdraw_deletes(self):
        res = self.post({"action": "withdraw", "idToken": "tok"})
        self.assertEqual(res.get_json(), {"consented": False})
        delete = [c for c in self.cursor.execute.call_args_list if "DELETE" in c.args[0]][0]
        self.assertEqual(delete.args[1], ("Utest",))

    def test_status(self):
        self.cursor.fetchone.return_value = (1,)
        self.assertEqual(self.post({"action": "status", "idToken": "tok"}).get_json(), {"consented": True})

    def test_invalid_action(self):
        self.assertEqual(self.post({"action": "drop", "idToken": "tok"}).status_code, 400)


if __name__ == "__main__":
    unittest.main()

import unittest

from imou_cloud import CloudError
from login_callback import auth_code, validate_callback


class CallbackTests(unittest.TestCase):
    callback = "https://project.example/callback?account=personal"

    def test_preserves_registration_and_recognizes_typed_code(self):
        self.assertEqual(validate_callback(self.callback), self.callback)
        self.assertEqual(auth_code("opaque_A+9=", self.callback), "opaque_A+9=")

    def test_decodes_one_code_and_preserves_registration_query(self):
        value = "https://PROJECT.example:443/callback?code=opaque%2BA%3D&account=personal"
        self.assertEqual(auth_code(value, self.callback), "opaque+A=")
        for tail in ("code=x", "code=x&account=other", "code=x&account=personal&account=other"):
            with self.subTest(tail=tail), self.assertRaises(CloudError):
                auth_code("https://project.example/callback?" + tail, self.callback)

    def test_rejects_invalid_callback_registration(self):
        for value in (
            "https://127.0.0.1:8000/receive",
            "http://project.example/cb",
            "https://[::1]/cb",
            "https://host.local/cb",
            "https://host.localhost/cb",
            "https://192.0.2.21/cb",
            "https://project.example:65537/cb",
            "https://someone@project.example/cb",
            "https://project.example/a#local",
            "https://project.example/cb?code=abc",
            "https://project.example/a%??",
        ):
            with self.subTest(value=value), self.assertRaises(CloudError):
                validate_callback(value)

    def test_wrong_target_or_ambiguous_response_is_rejected(self):
        base = "https://project.example/cb"
        for value in (
            base + "?code=1&code=2",
            base + "?code=",
            base + "?error=no&code=test",
            "https://project.example.evil.example/cb?code=x",
            "https://project.example/cb2?code=x",
            base + "?code=a%0Ab",
            base + "?code=x#code=y",
            "code=x",
            "/cb?code=x",
            "https://project.example:9443/cb?code=x",
            "x" * 4097,
        ):
            with self.subTest(value=value), self.assertRaises(CloudError):
                auth_code(value, base)

    def test_errors_do_not_include_codes_or_urls(self):
        with self.assertRaises(CloudError) as exc:
            auth_code("https://other.example/?code=do-not-display", self.callback)
        self.assertNotIn("do-not-display", str(exc.exception))
        self.assertNotIn("other.example", str(exc.exception))

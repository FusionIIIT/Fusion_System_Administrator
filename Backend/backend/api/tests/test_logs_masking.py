"""Secrets are masked before any log line is stored; paths are grouped by pattern."""
from django.test import SimpleTestCase

from api.logs.masking import is_probe, mask_text, mask_url, path_pattern


class MaskUrlTests(SimpleTestCase):
    def test_mask_url_hides_secret_params(self):
        self.assertEqual(
            mask_url("/api/x/?token=abc&page=2&Password=p"),
            "/api/x/?token=***&page=2&Password=***",
        )
        for name in ("otp", "csrf", "sessionid", "api_key", "code", "pwd", "secret", "auth"):
            with self.subTest(name=name):
                self.assertEqual(mask_url(f"/a/?{name}=s3cr3t&q=1"), f"/a/?{name}=***&q=1")

    def test_mask_url_without_query_is_unchanged(self):
        self.assertEqual(mask_url("/api/x/"), "/api/x/")
        self.assertEqual(mask_url(""), "")


class MaskTextTests(SimpleTestCase):
    def test_mask_text_hides_headers_cookies_jwt(self):
        out = mask_text("Authorization: Bearer abc.def.ghi")
        self.assertNotIn("abc.def.ghi", out)
        out = mask_text("Cookie: sessionid=xyz; csrftoken=qqq")
        self.assertNotIn("xyz", out)
        self.assertNotIn("qqq", out)
        jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJlX19fXw"
        self.assertEqual(mask_text(f"token was {jwt} here"), "token was *** here")

    def test_mask_text_hides_key_value_secrets(self):
        out = mask_text("bad login password=hunter2 for user x, otp: 123456")
        self.assertNotIn("hunter2", out)
        self.assertNotIn("123456", out)
        self.assertIn("for user x", out)

    def test_mask_text_handles_none_and_plain(self):
        self.assertEqual(mask_text(None), "")
        self.assertEqual(mask_text("plain message"), "plain message")


class PathPatternTests(SimpleTestCase):
    def test_path_pattern(self):
        self.assertEqual(path_pattern("/api/student/23BCS265/grades/"), "/api/student/:id/grades/")
        self.assertEqual(path_pattern("/api/x/42/"), "/api/x/:id/")
        self.assertEqual(
            path_pattern("/api/doc/3f2b8c1e-2a4b-4c6d-8e9f-0a1b2c3d4e5f/"), "/api/doc/:id/"
        )
        self.assertEqual(path_pattern("/api/x/42/?page=2"), "/api/x/:id/")
        self.assertEqual(path_pattern("/api/courses/"), "/api/courses/")
        self.assertEqual(path_pattern(""), "/")


class ProbeTests(SimpleTestCase):
    def test_is_probe(self):
        for method, path in (("GET", "/wp-login.php"), ("GET", "/.env"), ("GET", "/.git/config"),
                             ("GET", "/phpmyadmin/"), ("CONNECT", "/")):
            with self.subTest(path=path):
                self.assertTrue(is_probe(method, path))
        self.assertFalse(is_probe("POST", "/api/auth/login/"))
        self.assertFalse(is_probe("GET", "/sysadmin/logs"))


class MaskingSpeedTests(SimpleTestCase):
    """Masking runs inside the apps' error path, so hostile input must not make it slow."""

    def test_mask_text_is_fast_on_hostile_input(self):
        import time
        from api.logs.masking import mask_text
        for hostile in ("a-" * 100000, "pass" * 50000, "eyJ-" * 50000, "token " * 30000,
                        "x_password_y" * 15000, '"' * 200000):
            started = time.perf_counter()
            mask_text(hostile)
            self.assertLess(time.perf_counter() - started, 0.5, hostile[:12])

    def test_masking_still_finds_secrets_after_long_text(self):
        from api.logs.masking import mask_text
        out = mask_text("a-" * 5000 + " password=hunter2 X-Auth-Token: abc123 'secret_key': 's3'")
        self.assertNotIn("hunter2", out)
        self.assertNotIn("abc123", out)
        self.assertNotIn("s3'", out)

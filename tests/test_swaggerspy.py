import ast
import importlib.util
from pathlib import Path
import re
import unittest
from unittest.mock import MagicMock, patch

REPO_ROOT = Path(__file__).resolve().parent.parent
SWAGGERSPY_PATH = REPO_ROOT / "swaggerspy.py"


def load_swaggerspy_module():
    """Import swaggerspy.py directly from the repository root."""
    spec = importlib.util.spec_from_file_location("swaggerspy", SWAGGERSPY_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestSyntaxAndModuleLoad(unittest.TestCase):
    def test_swaggerspy_valid_python_syntax(self):
        source = SWAGGERSPY_PATH.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(SWAGGERSPY_PATH))
        compile(tree, filename=str(SWAGGERSPY_PATH), mode="exec")

    def test_swaggerspy_imports_cleanly(self):
        module = load_swaggerspy_module()
        self.assertTrue(hasattr(module, "regex_patterns"))
        self.assertTrue(callable(module.check_regex))
        self.assertTrue(callable(module.process_url))
        self.assertTrue(callable(module.parse_data_api))
        self.assertTrue(callable(module.get_urls))


class TestRegexPatterns(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = load_swaggerspy_module()
        cls.patterns = cls.module.regex_patterns

    def test_regex_patterns_is_non_empty_dict_of_strings(self):
        self.assertIsInstance(self.patterns, dict)
        self.assertGreater(len(self.patterns), 0)
        for name, pattern in self.patterns.items():
            with self.subTest(pattern=name):
                self.assertIsInstance(name, str)
                self.assertTrue(name)
                self.assertIsInstance(pattern, str)
                self.assertTrue(pattern)

    def test_all_regex_patterns_compile(self):
        for name, pattern in self.patterns.items():
            with self.subTest(pattern=name):
                compiled = re.compile(pattern)
                self.assertIsNotNone(compiled)

    def test_no_malformed_multiline_concatenation_artifacts(self):
        for name, pattern in self.patterns.items():
            with self.subTest(pattern=name):
                self.assertNotIn("\n", pattern)
                self.assertNotIn("\t", pattern)
                self.assertNotIn('r"', pattern)

    def test_no_duplicate_pattern_values(self):
        seen = {}
        for name, pattern in self.patterns.items():
            with self.subTest(pattern=name):
                self.assertNotIn(
                    pattern,
                    seen,
                    msg=f"{name!r} duplicates {seen.get(pattern)!r}",
                )
                seen[pattern] = name

    def test_known_patterns_match_expected_samples(self):
        samples = [
            ("possible_Creds", "password=supersecret"),
            ("possible_Creds", 'pwd: "hunter2"'),
            ("possible_Creds", 'passwd="admin123"'),
            ("possible_Creds", "password is letmein"),
            ("Generic Secret Key (Base64)", 'secret_key = "c2VjcmV0X2tleV9leGFtcGxl"'),
            ("API Key Generic", 'api_key = "abcd1234efgh5678ijkl"'),
            ("JIRA Personal Access Token (PAT) Regex", "ATATTAC" + "a1B2c3D4" * 3),
            ("NPM Access Token", "npm_" + "A1b2C3" * 6),
            ("GitHub Personal Access Token (PAT)", "ghp_" + "A1b2C3" * 6),
            ("Git Credential", "https://alice:s3cr3t@github.com"),
            (
                "slack_webhook",
                "https://hooks.slack.com/services/T12345678/B12345678/" + "A1b2C3d4" * 3,
            ),
            ("MySQL URI", "mysql://dbuser:dbpass@db.example.com:3306/appdb"),
            ("email", "security@example.com"),
            ("ip", "192.168.1.10"),
        ]
        for name, sample in samples:
            with self.subTest(pattern=name, sample=sample):
                self.assertIn(name, self.patterns)
                self.assertIsNotNone(
                    re.search(self.patterns[name], sample),
                    msg=f"Pattern {name!r} failed to match {sample!r}",
                )

    def test_possible_creds_ignores_unrelated_text(self):
        pattern = self.patterns["possible_Creds"]
        self.assertIsNone(re.search(pattern, "user profile updated successfully"))


class TestCoreFunctions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = load_swaggerspy_module()

    def test_check_regex_returns_match_and_none(self):
        patterns = {"email": self.module.regex_patterns["email"]}
        name, matched = self.module.check_regex("contact admin@example.com now", patterns)
        self.assertEqual(name, "email")
        self.assertEqual(matched, "admin@example.com")

        self.assertEqual(
            self.module.check_regex("no secrets on this line", patterns),
            (None, None),
        )

    def test_parse_data_api_extracts_urls_and_handles_invalid_input(self):
        payload = {
            "apis": [
                {
                    "properties": [
                        {"url": "https://api.example.com/v1/swagger.json"},
                        {"url": ""},
                        {"type": "other"},
                    ]
                },
                {
                    "properties": [
                        {"url": "https://api.example.com/v2/swagger.json"},
                    ]
                },
            ]
        }
        self.assertEqual(
            self.module.parse_data_api(payload),
            [
                "https://api.example.com/v1/swagger.json",
                "https://api.example.com/v2/swagger.json",
            ],
        )
        self.assertEqual(self.module.parse_data_api({}), [])
        self.assertEqual(self.module.parse_data_api(None), [])

    def test_process_url_handles_matches_non_200_and_exceptions(self):
        patterns = {"email": self.module.regex_patterns["email"]}

        ok_response = MagicMock(
            status_code=200,
            text="first line clean\ncontact ops@example.com\nthird line clean",
        )
        with patch.object(self.module.requests, "get", return_value=ok_response):
            self.assertEqual(
                self.module.process_url("https://example.com/spec.json", patterns),
                [("email", "ops@example.com")],
            )

        not_found = MagicMock(status_code=404, text="contact ops@example.com")
        with patch.object(self.module.requests, "get", return_value=not_found):
            self.assertEqual(
                self.module.process_url("https://example.com/missing.json", patterns),
                [],
            )

        with patch.object(
            self.module.requests,
            "get",
            side_effect=RuntimeError("network failure"),
        ):
            self.assertEqual(
                self.module.process_url("https://example.com/error.json", patterns),
                [],
            )

    def test_get_urls_paginates_and_filters_empty_entries(self):
        first_page = {
            "totalCount": 150,
            "apis": [{"properties": [{"url": "https://example.com/1.json"}]}],
        }
        second_page = {
            "apis": [{"properties": [{"url": "https://example.com/2.json"}, {"url": ""}]}],
        }

        mock_session = MagicMock()
        mock_session.get.return_value.json.return_value = first_page

        with patch.object(self.module.requests, "Session", return_value=mock_session):
            with patch.object(self.module, "make_request", return_value=second_page) as mock_make_request:
                urls = self.module.get_urls("example.com")

        self.assertEqual(
            urls,
            ["https://example.com/1.json", "https://example.com/2.json"],
        )
        mock_make_request.assert_called_once()


if __name__ == "__main__":
    unittest.main()

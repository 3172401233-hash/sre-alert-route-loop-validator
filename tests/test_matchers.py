import unittest

from alertrouter.model import Matcher, RouteConfigError


class MatcherTest(unittest.TestCase):
    def test_parse_quoted_string_matchers(self):
        matcher = Matcher.parse('severity="critical"')
        self.assertEqual(matcher.label, "severity")
        self.assertEqual(matcher.op, "=")
        self.assertEqual(matcher.value, "critical")

        regex_matcher = Matcher.parse("team=~'sre|dba'")
        self.assertEqual(regex_matcher.op, "=~")
        self.assertEqual(regex_matcher.value, "sre|dba")

    def test_equality_and_inequality(self):
        labels = {"severity": "critical"}
        self.assertTrue(Matcher("severity", "=", "critical").matches(labels))
        self.assertFalse(Matcher("severity", "!=", "critical").matches(labels))
        self.assertTrue(Matcher("severity", "!=", "warning").matches(labels))

    def test_anchored_regex_and_missing_label(self):
        matcher = Matcher("team", "=~", "sre|dba")
        self.assertTrue(matcher.matches({"team": "dba"}))
        self.assertFalse(matcher.matches({"team": "sre-emea"}))
        self.assertFalse(matcher.matches({}))
        negated = Matcher("team", "!~", "sre.*")
        self.assertTrue(negated.matches({"team": "dba"}))

    def test_invalid_regex_raises_config_error(self):
        with self.assertRaises(RouteConfigError):
            Matcher("team", "=~", "(")

    def test_invalid_parse_raises_config_error(self):
        with self.assertRaises(RouteConfigError):
            Matcher.parse("no-operator")


if __name__ == "__main__":
    unittest.main()

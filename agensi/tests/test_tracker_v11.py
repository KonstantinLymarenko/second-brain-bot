import importlib.util
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location("tracker", Path(__file__).resolve().parents[1] / "second-brain-career-assistant/scripts/tracker.py")
tracker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tracker)

BASE = dict(company="Fictional Tech", title="Engineer", location="Remote", url="https://example.com/jobs?jobId=42", status="Saved")


class TrackerTests(unittest.TestCase):
    def upsert(self, records=None, confirm=None, **changes):
        request = {"records": records or [], "action": "upsert", "record": dict(BASE, **changes)}
        if confirm is not None:
            request["confirm_applied"] = confirm
        return tracker.run(request)

    def test_tracking_tags_deduplicate(self):
        first = self.upsert()
        second = self.upsert(first["records"], url="https://example.com/jobs/?UTM_source=board&jobId=42&gclid=ad#section", status="Prepared")
        self.assertEqual(len(second["records"]), 1)
        self.assertEqual(first["records"][0]["id"], second["records"][0]["id"])
        self.assertEqual(second["counts"]["Prepared"], 1)

    def test_distinct_job_ids(self):
        first = self.upsert()
        second = self.upsert(first["records"], url="https://example.com/jobs?jobId=43&utm_campaign=x")
        self.assertEqual(len(second["records"]), 2)

    def test_combined_query_order(self):
        first = self.upsert(url="https://example.com/jobs?jobId=42&region=eu")
        second = self.upsert(first["records"], url="https://example.com/jobs?region=eu&jobId=42&fbclid=x")
        self.assertEqual(len(second["records"]), 1)

    def test_new_applied_requires_confirmation(self):
        for value in (None, False, "true", 1):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.upsert(confirm=value, status="Applied")

    def test_transition_requires_confirmation(self):
        existing = self.upsert()["records"]
        with self.assertRaises(ValueError):
            self.upsert(existing, status="Applied")
        self.assertEqual(existing[0]["status"], "Saved")
        updated = self.upsert(existing, confirm=True, status="Applied")
        self.assertEqual(updated["counts"]["Applied"], 1)
        self.assertEqual(updated["records"][0]["id"], existing[0]["id"])

    def test_existing_applied_update(self):
        first = self.upsert(confirm=True, status="Applied")
        second = self.upsert(first["records"], status="Applied", next_action="Follow up")
        self.assertEqual(second["records"][0]["next_action"], "Follow up")

    def test_other_records_preserved(self):
        first = self.upsert()["records"]
        second = self.upsert(first, company="Other", url="https://example.com/jobs?jobId=99")
        self.assertEqual(second["records"][0], first[0])
        self.assertEqual(second["counts"]["Saved"], 2)

    def test_bad_input(self):
        with self.assertRaises(ValueError):
            self.upsert(status="Unknown")
        with self.assertRaises(ValueError):
            self.upsert(url="invalid")

    def test_ambiguous_duplicates(self):
        first = self.upsert()["records"]
        duplicated = first + [dict(first[0], id="other")]
        with self.assertRaises(ValueError):
            self.upsert(duplicated)

    def test_summary_preserves_legacy_records(self):
        legacy = [dict(BASE, id="legacy", status="Applied")]
        self.assertEqual(tracker.run({"records": legacy, "action": "summary"})["counts"]["Applied"], 1)


if __name__ == "__main__":
    unittest.main()

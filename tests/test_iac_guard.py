"""Terraform state-migration classifier (docs/SPEC-controller-intelligence.md C8), task G.

Pure text: master/controller/iac_guard.py reads a unified diff as `git diff` prints it and warns about
changes likely to need a Terraform state migration. A warning is never proof, and it blocks nothing.

Run: python3 -m unittest -v tests/test_iac_guard.py
"""
import difflib
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "master" / "controller"))
import iac_guard as G  # noqa: E402

DATASET = 'resource "google_bigquery_dataset" "silver_mdm" {\n  dataset_id = "silver_mdm"\n}\n'


def diff(path, before, after):
    """A git-style unified diff of one file, as `git diff` prints it."""
    body = "".join(difflib.unified_diff(before.splitlines(True), after.splitlines(True),
                                        fromfile="a/" + path, tofile="b/" + path))
    return "diff --git a/%s b/%s\n%s" % (path, path, body)


def kinds(warnings):
    return [w["kind"] for w in warnings]


def swap(path, old_type, new_type, name="silver_mdm"):
    return diff(path,
                'resource "%s" "%s" {\n  dataset_id = "%s"\n}\n' % (old_type, name, name),
                'resource "%s" "%s" {\n  dataset_id = "%s"\n}\n' % (new_type, name, name))


class Classify(unittest.TestCase):
    def test_type_swap_same_name(self):
        w = G.classify(swap("infra/main.tf",
                            "google_bigquery_dataset_iam_member", "google_bigquery_dataset_access"))
        self.assertEqual(kinds(w), ["type_swap"])
        self.assertEqual(w[0]["file"], "infra/main.tf")
        self.assertEqual(set(w[0]), {"file", "kind", "detail"})

    def test_rename_with_moved_block_is_quiet(self):
        before = 'resource "google_bigquery_dataset" "old" {\n  dataset_id = "silver_mdm"\n}\n'
        after = ('resource "google_bigquery_dataset" "new" {\n  dataset_id = "silver_mdm"\n}\n'
                 '\nmoved {\n  from = google_bigquery_dataset.old\n  to   = google_bigquery_dataset.new\n}\n')
        self.assertEqual(G.classify(diff("infra/main.tf", before, after)), [])

    def test_removed_resource_without_removed_block_warns(self):
        kept = 'resource "google_bigquery_dataset" "other" {\n  dataset_id = "other"\n}\n'
        w = G.classify(diff("infra/main.tf", DATASET + kept, kept))
        self.assertEqual(kinds(w), ["resource_removed"])
        self.assertEqual(w[0]["file"], "infra/main.tf")

    def test_removed_resource_with_removed_block_is_quiet(self):
        kept = 'resource "google_bigquery_dataset" "other" {\n  dataset_id = "other"\n}\n'
        after = (kept + "\nremoved {\n  from = google_bigquery_dataset.silver_mdm\n"
                 "  lifecycle {\n    destroy = false\n  }\n}\n")
        self.assertEqual(G.classify(diff("infra/main.tf", DATASET + kept, after)), [])

    def test_rename_without_moved_block_warns_address_move(self):
        before = 'resource "google_bigquery_dataset" "old" {\n  dataset_id = "silver_mdm"\n}\n'
        after = 'resource "google_bigquery_dataset" "new" {\n  dataset_id = "silver_mdm"\n}\n'
        w = G.classify(diff("infra/main.tf", before, after))
        self.assertEqual(kinds(w), ["address_move"])

    def test_module_rename_without_moved_block_warns_address_move(self):
        before = 'module "storage" {\n  source = "./modules/bucket"\n}\n'
        after = 'module "storage_v2" {\n  source = "./modules/bucket"\n}\n'
        w = G.classify(diff("infra/main.tf", before, after))
        self.assertEqual(kinds(w), ["address_move"])

    def test_python_only_diff_is_quiet(self):
        before = "def f():\n    return 1\n"
        after = "def f():\n    return 2\n"
        self.assertEqual(G.classify(diff("master/controller/tasks.py", before, after)), [])

    def test_new_resource_alone_is_quiet(self):
        self.assertEqual(G.classify(diff("infra/main.tf", "", DATASET)), [])

    def test_two_files_come_back_in_diff_order(self):
        w = G.classify(swap("infra/a.tf", "google_bigquery_dataset_iam_member", "google_bigquery_dataset_access")
                       + swap("infra/b.tf", "google_bigquery_dataset_iam_member", "google_bigquery_dataset_access"))
        self.assertEqual([(x["file"], x["kind"]) for x in w],
                         [("infra/a.tf", "type_swap"), ("infra/b.tf", "type_swap")])

    def test_same_warning_is_not_repeated(self):
        # Two hunks of one file remove the same block: one warning, not two.
        text = ("diff --git a/infra/main.tf b/infra/main.tf\n"
                "--- a/infra/main.tf\n"
                "+++ b/infra/main.tf\n"
                "@@ -1,3 +0,0 @@\n"
                '-resource "google_bigquery_dataset" "silver_mdm" {\n'
                '-  dataset_id = "silver_mdm"\n'
                "-}\n"
                "@@ -10,3 +0,0 @@\n"
                '-resource "google_bigquery_dataset" "silver_mdm" {\n'
                '-  dataset_id = "silver_mdm"\n'
                "-}\n")
        w = G.classify(text)
        self.assertEqual(kinds(w), ["resource_removed"])

    def test_twenty_thousand_removed_and_added_declarations_give_one_finding_each(self):
        count = 20000
        before = "".join('resource "t_old" "r%d" {\n}\n' % i for i in range(count))
        after = "".join('resource "t_new" "r%d" {\n}\n' % i for i in range(count))
        w = G.classify(diff("infra/big.tf", before, after))
        self.assertEqual(len(w), count)

    def test_empty_diff_is_quiet(self):
        self.assertEqual(G.classify(""), [])


if __name__ == "__main__":
    unittest.main()

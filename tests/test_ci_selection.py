import unittest

from runtime.catalog import ci_matrix
from runtime.ci_selection import production_inputs_changed, select


class MatrixSelectionTests(unittest.TestCase):
    def setUp(self):
        self.rows = ci_matrix()["include"]

    def test_wine_dockerfile_selects_both_channels(self):
        selected = select(self.rows, ["container/runtimes/wine/Dockerfile"])
        self.assertEqual(len(selected), 6)
        self.assertEqual({r["provider"] for r in selected}, {"wine", "staging"})

    def test_proton_dockerfile_selects_only_proton(self):
        selected = select(self.rows, ["container/runtimes/umu-proton-ge/Dockerfile"])
        self.assertEqual(len(selected), 3)
        self.assertEqual({r["provider"] for r in selected}, {"umu-proton-ge"})

    def test_shared_or_unknown_change_selects_full_matrix(self):
        self.assertEqual(select(self.rows, ["container/selkies/root/foo"]), self.rows)
        self.assertEqual(select(self.rows, ["runtime/catalog.json"]), self.rows)

    def test_proof_and_candidate_changes_do_not_move_production_tags(self):
        for row in self.rows:
            self.assertFalse(production_inputs_changed(row, [
                ".github/workflows/containers.yml", "tests/smoke-shell-runtime.sh",
                "container/runtimes/candidate/Dockerfile", "container/oci_transport.py",
            ]))
            self.assertTrue(production_inputs_changed(row, [row["dockerfile"]]))
            self.assertTrue(production_inputs_changed(row, ["container/selkies/root/overlay"]))


if __name__ == "__main__":
    unittest.main()

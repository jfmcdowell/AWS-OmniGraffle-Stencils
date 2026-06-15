import gzip
import plistlib
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import convert


class VisibleLabelTests(unittest.TestCase):
    def test_derive_name_cleans_partial_opensearch_resource_repeats(self):
        self.assertEqual(
            convert.derive_name("Res_Amazon-OpenSearch-Service_OpenSearch-Ingestion_48"),
            "Amazon OpenSearch Ingestion",
        )
        self.assertEqual(
            convert.derive_name("Res_Amazon-OpenSearch-Service_OpenSearch-Dashboards_48"),
            "Amazon OpenSearch Dashboards",
        )

    def test_build_plist_can_emit_visible_label_groups(self):
        item = {
            "bounds": "{{0, 0}, {64, 64}}",
            "name": "Amazon EC2",
            "notes": "Amazon EC2",
        }

        data = gzip.decompress(
            convert.build_plist([item], "pdf", 160, 160, visible_labels=True)
        )
        plist = plistlib.loads(data)
        graphics = plist["Sheets"][0]["GraphicsList"]

        self.assertEqual(graphics[0]["Class"], "Group")
        self.assertEqual(graphics[0]["Name"], "Amazon EC2")
        self.assertEqual(graphics[0]["Graphics"][0]["ImageID"], 1)
        self.assertIn("Amazon EC2", graphics[0]["Graphics"][1]["Text"]["Text"])
        self.assertEqual(graphics[0]["Graphics"][1]["Bounds"], "{{0, 66}, {160, 30}}")

    def test_with_category_icons_prepends_matching_category_icon(self):
        groups = [("Analytics", [Path("Arch_Amazon-Athena_64.svg")])]
        category_icons = [
            Path("Arch-Category_Analytics_64.svg"),
            Path("Arch-Category_Compute_64.svg"),
        ]

        merged = convert.with_category_icons(groups, category_icons)

        self.assertEqual(
            merged,
            [(
                "Analytics",
                [
                    Path("Arch-Category_Analytics_64.svg"),
                    Path("Arch_Amazon-Athena_64.svg"),
                ],
            )],
        )


if __name__ == "__main__":
    unittest.main()

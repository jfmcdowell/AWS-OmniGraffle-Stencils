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


class GroupContainerTests(unittest.TestCase):
    def test_group_style_maps_known_icons_and_strips_suffixes(self):
        self.assertEqual(convert.group_style("Region_32"), ("#00A4A6", "dotted", "left"))
        self.assertEqual(convert.group_style("AWS-Cloud-logo_32_Dark"),
                         ("#232F3E", "solid", "left"))
        self.assertEqual(convert.group_style("Auto-Scaling-group_32"),
                         ("#ED7100", "dashed", "center"))
        # AWS-Cloud must not be shadowed by AWS-Cloud-logo
        self.assertEqual(convert.group_style("AWS-Cloud_32"), ("#232F3E", "solid", "left"))

    def test_group_style_unknown_falls_back_to_default(self):
        self.assertEqual(convert.group_style("Some-Future-Group_32"),
                         convert._GROUP_STYLE_DEFAULT)

    def test_hex_to_rgb(self):
        self.assertEqual(convert.hex_to_rgb("#000000"), ("0", "0", "0"))
        self.assertEqual(convert.hex_to_rgb("#FFFFFF"), ("1", "1", "1"))

    def test_container_item_emits_styled_box_icon_and_label(self):
        item = {
            "bounds": "{{0, 0}, {200, 160}}",
            "name": "Region",
            "notes": "Region",
            "kind": "container",
            "icon_w": 40, "icon_h": 40,
            "color": "#00A4A6", "border": "dotted", "placement": "left",
        }
        data = gzip.decompress(convert.build_plist([item], "pdf", 200, 160))
        plist = plistlib.loads(data)
        group = plist["Sheets"][0]["GraphicsList"][0]
        self.assertEqual(group["Class"], "Group")
        box, icon, text = group["Graphics"]
        self.assertEqual(box["Shape"], "Rectangle")
        self.assertEqual(box["Style"]["stroke"]["Pattern"], 2)  # dotted
        self.assertEqual(box["Style"]["stroke"]["Color"]["r"], "0")
        self.assertEqual(icon["ImageID"], 1)
        self.assertEqual(text["Text"]["Align"], 0)  # left
        self.assertIn("Region", text["Text"]["Text"])


if __name__ == "__main__":
    unittest.main()

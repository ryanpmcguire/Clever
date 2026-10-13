from __future__ import annotations

import copy
import unittest

from source.manifest import apply_config


class ApplyConfigTests(unittest.TestCase):
    def manifest(self) -> dict:
        return {
            "compiler": {"cxx": "clang", "std": "c++23"},
            "configs": {
                "release": {
                    "defines": ["NDEBUG"],
                    "compile_flags": ["-O3"],
                    "link_flags": ["-s"],
                    "module_aliases": {
                        "RBAHAL.Board": "RBAHAL.Board.Test",
                    },
                    "targets": {
                        "App": {
                            "link_libraries": ["release/TKernel.lib"],
                            "defines_add": ["APP_RELEASE"],
                        }
                    },
                }
            },
            "targets": [
                {
                    "name": "Core",
                    "kind": "static",
                    "defines": ["CORE"],
                    "compile_flags": ["-O0"],
                },
                {
                    "name": "App",
                    "kind": "exe",
                    "defines": ["APP"],
                    "compile_flags": ["-O0"],
                    "link_flags": ["base-link"],
                    "link_libraries": ["debug/TKernel.lib"],
                },
            ],
        }

    def test_target_replacement_and_addition(self) -> None:
        manifest = self.manifest()
        apply_config(manifest, "release")

        core, app = manifest["targets"]
        self.assertEqual(core["defines"], ["CORE", "NDEBUG"])
        self.assertEqual(core["compile_flags"], ["-O0", "-O3"])
        self.assertNotIn("link_flags", core)
        self.assertEqual(app["defines"], ["APP", "APP_RELEASE", "NDEBUG"])
        self.assertEqual(app["compile_flags"], ["-O0", "-O3"])
        self.assertEqual(app["link_flags"], ["base-link", "-s"])
        self.assertEqual(app["link_libraries"], ["release/TKernel.lib"])
        self.assertEqual(
            manifest["module_aliases"]["RBAHAL.Board"],
            "RBAHAL.Board.Test",
        )

    def test_config_does_not_mutate_a_separate_manifest(self) -> None:
        configured = self.manifest()
        untouched = copy.deepcopy(configured)
        apply_config(configured, "release")
        self.assertEqual(
            untouched["targets"][1]["link_libraries"],
            ["debug/TKernel.lib"],
        )

    def test_unknown_target_is_rejected(self) -> None:
        manifest = self.manifest()
        manifest["configs"]["release"]["targets"] = {"Missing": {}}
        with self.assertRaisesRegex(RuntimeError, "unknown target 'Missing'"):
            apply_config(manifest, "release")

    def test_unknown_field_is_rejected(self) -> None:
        manifest = self.manifest()
        manifest["configs"]["release"]["targets"]["App"] = {"output": "other.exe"}
        with self.assertRaisesRegex(RuntimeError, "cannot override target field 'output'"):
            apply_config(manifest, "release")

    def test_override_value_must_be_a_list(self) -> None:
        manifest = self.manifest()
        manifest["configs"]["release"]["targets"]["App"] = {
            "link_libraries": "release/TKernel.lib"
        }
        with self.assertRaisesRegex(RuntimeError, "must be a list"):
            apply_config(manifest, "release")

    def test_module_aliases_must_be_an_object(self) -> None:
        manifest = self.manifest()
        manifest["configs"]["release"]["module_aliases"] = []
        with self.assertRaisesRegex(RuntimeError, "module_aliases.*object"):
            apply_config(manifest, "release")


if __name__ == "__main__":
    unittest.main()

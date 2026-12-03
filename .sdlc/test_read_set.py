"""The reuse dispatcher reads only final diff files, including new source files."""

import json
import unittest

import read_set
from fixture_repository import SDLC, RouterRepositoryTestCase
from git_query import changed_paths

READ_SET_SCRIPT = SDLC / "read_set.py"
MODULE = "x = 1\n" * 40


class ReuseReadSetTest(RouterRepositoryTestCase):
    def setUp(self):
        super().setUp()
        self.write("app/api/helpers.py", "def helper():\n    return 4\n")
        self.write("app/generated/schema.py", "SCHEMA = {}\n")
        self.write("app/logo.png", "\x89PNG\x00binary")
        self.write("app/narrative.ts", 'const MARKER = "\x00SENT\x00";\n')
        self.write(".gitattributes", "app/narrative.ts diff\n")
        self.write("vendor/lib/util.py", "def util():\n    return 4\n")
        self.commit()

    def members(self):
        return read_set.members(self.scope, read_set.text_paths(self.root, changed_paths(self.root)))

    def test_clean_repository_has_no_reuse_slices(self):
        result = self.run_script(READ_SET_SCRIPT)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), [])

    def test_only_edited_and_new_text_files_are_read_not_their_neighbors(self):
        self.write("app/api/views.py", "def view():\n    return 20\n")
        self.write("app/new feature.py", "NEW = True\n")
        self.write("app/logo.png", "\x89PNG\x00changed")
        self.write("app/generated/schema.py", "SCHEMA = {'new': True}\n")
        self.write("vendor/lib/util.py", "def util():\n    return 40\n")
        self.assertEqual(self.members(), ["app/api/views.py", "app/new feature.py"])
        result = self.run_script(READ_SET_SCRIPT)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([path for chunk in json.loads(result.stdout) for path in chunk["files"]], self.members())

    def test_staged_rename_and_untracked_file_with_literal_pathspec_are_included(self):
        self.git("mv", "app/core.py", "app/renamed.py")
        self.write("app/[new].py", "NEW = True\n")
        self.assertEqual(self.members(), ["app/[new].py", "app/renamed.py"])

    def test_deleted_binary_and_empty_files_do_not_trigger_a_whole_repository_scan(self):
        self.git("rm", "app/core.py")
        self.write("app/empty.py", "")
        self.write("app/logo.png", "\x00new binary")
        self.assertEqual(self.members(), [])

    def test_attributes_can_mark_a_changed_source_file_with_nul_as_text(self):
        self.write("app/narrative.ts", 'const MARKER = "\x00NEW\x00";\n')
        self.assertEqual(self.members(), ["app/narrative.ts"])

    def test_slices_partition_only_changed_files_without_repeating_them(self):
        for name in ("alpha", "beta", "gamma"):
            self.write(f"app/modules/{name}.py", MODULE)
        self.write("app/zbig.py", "y = 2\n" * 100)
        cut = read_set.slices(self.root, self.members(), limit=480)
        self.assertEqual([(chunk.files, chunk.size) for chunk in cut], [
            (("app/modules/alpha.py", "app/modules/beta.py"), 480),
            (("app/modules/gamma.py",), 240),
            (("app/zbig.py",), 600),
        ])


if __name__ == "__main__":
    unittest.main()

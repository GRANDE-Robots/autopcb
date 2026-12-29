"""test_render_views.py: check how the rendered views are bound to their source files.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import tempfile
import unittest
from pathlib import Path

from core.export_helpers import assert_current_inputs, sha
from core.paths import long_path
from review.render_views import ViewRender


class RenderedSourceTests(unittest.TestCase):
    """Tests of the input checks that ``review render`` makes around a rendering."""

    def test_changed_source_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            board = Path(folder) / "board"
            board.write_text("before")
            recorded = {"board": sha(board)}
            assert_current_inputs(folder, recorded, {})
            board.write_text("after")
            with self.assertRaisesRegex(RuntimeError, "changed"):
                assert_current_inputs(folder, recorded, {})

    def test_a_file_outside_the_project_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder) / "project"
            project.mkdir()
            outside = Path(folder) / "outside"
            outside.write_text("outside")
            with self.assertRaisesRegex(RuntimeError, "project file"):
                assert_current_inputs(project, {}, {"../outside": sha(outside)})

    def test_library_files_are_tracked_also_with_long_paths(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder).resolve() / "project"
            library = project / "libraries" / ("x" * 100 + ".pretty")
            library.mkdir(parents=True)
            for name in ("board.kicad_pcb", "board.kicad_sch", "fp-lib-table"):
                (project / name).write_text(name)
            (library / "Thumbs.db").write_text("cache")
            footprint = long_path(library) / ("y" * 120 + ".kicad_mod")
            footprint.write_text("footprint")
            try:
                view = ViewRender(project, Path(folder) / "views", None)
                self.assertEqual(
                    view.library_hashes(),
                    {
                        f"libraries/{library.name}/{footprint.name}": sha(footprint),
                        "fp-lib-table": sha(project / "fp-lib-table"),
                    },
                )
            finally:
                footprint.unlink()


if __name__ == "__main__":
    unittest.main()

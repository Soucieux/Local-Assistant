"""The preparation script must write the sqlite-vec header the app target includes.

The pinned sqlite-vec archive ships its header only as a template, and Git ignores the finished
file. While the script generated the ``.c`` file alone, a clean checkout prepared without an error
and then could not compile.

Run by hand from the project root:
``/usr/bin/python3 -m unittest discover -s Scripts -p 'test_*.py'``
"""

from __future__ import annotations

import pathlib
import tempfile
import unittest

from prepare_dependencies import SQLITE_VEC_SOURCE_DATE, write_sqlite_vec_header

REVISION = "0123456789abcdef0123456789abcdef01234567"
TEMPLATE = """#define SQLITE_VEC_VERSION "v${VERSION}"
#define SQLITE_VEC_DATE "${DATE}"
#define SQLITE_VEC_SOURCE "${SOURCE}"
#define SQLITE_VEC_VERSION_MAJOR ${VERSION_MAJOR}
#define SQLITE_VEC_VERSION_MINOR ${VERSION_MINOR}
#define SQLITE_VEC_VERSION_PATCH ${VERSION_PATCH}
"""


class SQLiteVecHeaderTests(unittest.TestCase):
    """Behaviour of the header written from sqlite-vec's template."""

    def setUp(self) -> None:
        """Create a vendored source directory and the header path beside it."""
        temporary = tempfile.TemporaryDirectory(prefix="local-assistant-header-")
        self.addCleanup(temporary.cleanup)
        self.source = pathlib.Path(temporary.name)
        self.header = self.source / "sqlite-vec.h"

    def test_header_carries_the_pinned_version_and_revision(self) -> None:
        """A prerelease version fills every field, its numeric parts without the suffix."""
        (self.source / "VERSION").write_text("0.1.10-alpha.4\n")
        (self.source / "sqlite-vec.h.tmpl").write_text(TEMPLATE)

        write_sqlite_vec_header(self.source, REVISION, self.header)

        self.assertEqual(
            self.header.read_text(),
            '#define SQLITE_VEC_VERSION "v0.1.10-alpha.4"\n'
            f'#define SQLITE_VEC_DATE "{SQLITE_VEC_SOURCE_DATE}"\n'
            f'#define SQLITE_VEC_SOURCE "{REVISION}"\n'
            "#define SQLITE_VEC_VERSION_MAJOR 0\n"
            "#define SQLITE_VEC_VERSION_MINOR 1\n"
            "#define SQLITE_VEC_VERSION_PATCH 10\n",
        )

    def test_unknown_template_value_stops_preparation(self) -> None:
        """A later pin whose template needs another value fails here, not in the compiler."""
        (self.source / "VERSION").write_text("0.2.0\n")
        (self.source / "sqlite-vec.h.tmpl").write_text(TEMPLATE + "${NEW_VALUE}\n")

        with self.assertRaises(KeyError):
            write_sqlite_vec_header(self.source, REVISION, self.header)
        self.assertFalse(self.header.exists())


if __name__ == "__main__":
    unittest.main()

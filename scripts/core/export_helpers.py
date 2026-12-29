"""export_helpers.py: small helpers for exports: file hashes, JSON records and input checks.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import hashlib
import json
from pathlib import Path


class Require:
    """Turns a failed condition into a RuntimeError."""

    def __call__(self, test, message):
        """Raise RuntimeError with ``message`` unless ``test`` is true."""
        if not test:
            raise RuntimeError(message)


class Sha:
    """Hashes a file."""

    def __call__(self, path):
        """Return the hex SHA-256 of the file at ``path``."""
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()


require = Require()
sha = Sha()


class WriteJson:
    """Writes a deterministic JSON file."""

    def __call__(self, path, obj):
        """Write ``obj`` as indented, key-sorted JSON ending in a newline."""
        Path(path).write_text(
            json.dumps(obj, indent=2, sort_keys=True) + "\n", encoding="utf8"
        )


writejson = WriteJson()


class AssertCurrentInputs:
    """Proves recorded input hashes still match the files on disk."""

    def __call__(self, project, source, dependencies):
        """Require every recorded project file to exist, stay inside the project and match its hash.

        Inputs:
            project: Project folder.
            source: Relative path to hash, for the primary inputs.
            dependencies: Relative path to hash, for the supporting inputs.
        Outputs:
            None. Raises RuntimeError for a malformed or absolute entry, a path
            outside the project or missing, or a changed file.
        """
        root = Path(project).resolve()
        require(
            isinstance(source, dict) and isinstance(dependencies, dict),
            "Invalid input identity",
        )
        for collection in (source, dependencies):
            for rel, digest in collection.items():
                require(
                    isinstance(rel, str) and isinstance(digest, str),
                    "Invalid input identity",
                )
                relative = Path(rel)
                candidate = (root / relative).resolve()
                require(
                    not relative.is_absolute()
                    and candidate.is_relative_to(root)
                    and candidate.is_file(),
                    "Input identity must name a project file: " + rel,
                )
                require(
                    sha(candidate) == digest, "Source changed during export: " + rel
                )


assert_current_inputs = AssertCurrentInputs()

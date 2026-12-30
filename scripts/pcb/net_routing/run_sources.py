"""run_sources.py: fingerprint the inputs of a run and refuse results when they change.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from pathlib import Path
from core.paths import data_path
from pcb.net_routing.native import Snapshot
from pcb.net_routing.native import sha


class SourceHashes:
    """Fingerprints the inputs that a run's results depend on."""

    def __call__(
        self, snapshot: Snapshot, project: Path, assets: Path
    ) -> dict[str, str]:
        """Return the SHA-256 of every input of a run by project-relative name.

        Inputs:
            snapshot: Private snapshot whose fingerprints cover the board and its
                dependencies.
            project: Project folder.
            assets: Folder that holds the project's AutoPCB files.
        Outputs:
            A map from input name to hash. The power-load budget and the current stackup
            are recorded as absent when missing.
        """
        result = {
            snapshot.input_name(path).as_posix(): digest
            for path, digest in snapshot.fingerprints.items()
        }
        for name in ("POWER_LOAD_BUDGET.csv", "STACKUP_CURRENT.json"):
            path = data_path(project, name)
            if path.is_file():
                result[snapshot.input_name(path).as_posix()] = sha(path)
            else:
                # Keep the source key used by existing runs when an input is absent.
                result[(assets / "design" / name).relative_to(project).as_posix()] = (
                    "absent"
                )
        return result


_source_hashes = SourceHashes()


class SourceCheck:
    """Checks that a run's inputs and routing policy are unchanged."""

    def __call__(
        self,
        snapshot: Snapshot,
        project: Path,
        assets: Path,
        expected: dict,
        policy: Path,
        policy_hash: str,
    ) -> None:
        """Raise RuntimeError when the snapshot, the input hashes or the policy changed.

        Inputs:
            snapshot: Private snapshot of the board.
            project: Project folder.
            assets: Folder that holds the project's AutoPCB files.
            expected: Input hashes recorded for the run.
            policy: Routing policy file.
            policy_hash: SHA-256 recorded for the policy file.
        """
        snapshot.check()
        if (
            _source_hashes(snapshot, project, assets) != expected
            or not policy.is_file()
            or sha(policy) != policy_hash
        ):
            raise RuntimeError(
                "Routing inputs or policy changed; discard this result and retry"
            )


_check_sources = SourceCheck()

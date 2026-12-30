"""findings.py: read the width findings of native DRC and compare its reports.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import json
import re
from collections import Counter
from decimal import Decimal

from pcb.widths.proofs import ConnectivityRegression


class DrcFindings:
    """Reads and compares native DRC reports."""

    @staticmethod
    def required_widths(report: dict) -> dict[str, int]:
        """Read independently measured native minima, refusing unknown report forms.

        Inputs:
            report: Native DRC report with its ``violations`` list.
        Outputs:
            Mapping from uuid to the largest minimum width reported for it, in nm.
            Raises ValueError when a width finding does not name exactly one copper
            item, has no minimum in mm, or the minimum is outside 0.15 to 20 mm.
        """
        result = {}
        for finding in report["violations"]:
            if finding["type"] != "track_width":
                continue
            items = finding.get("items", [])
            if len(items) != 1 or not items[0].get("uuid"):
                raise ValueError(
                    "A width finding must identify exactly one copper item"
                )
            match = re.search(
                r"\bmin width ([0-9]+(?:\.[0-9]+)?) mm\b", finding["description"]
            )
            if not match:
                raise ValueError("Native width finding has no supported minimum in mm")
            width = int(Decimal(match[1]) * 1000000)
            if width < 150000 or width > 20000000:
                raise ValueError(
                    "Native width minimum is outside supported fabrication bounds"
                )
            uid = items[0]["uuid"]
            result[uid] = max(width, result.get(uid, 0))
        return result

    @staticmethod
    def finding_key(value: dict, stable_neck_nets: frozenset, neck_regions) -> str:
        # Native neck warnings may choose either adjacent segment on reruns.
        # Accept another marker only on nets where the caller has proven the
        # connection did not narrow. Require the same measured widths and count.
        """Identify a finding so that two reports can be compared.

        Native neck warnings may choose either adjacent segment on reruns. Accept
        another marker only on nets where the caller has proven the connection did not
        narrow, and require the same measured widths and count.

        Inputs:
            value: One finding.
            stable_neck_nets: Nets whose connection did not narrow.
            neck_regions: Mapping from uuid to the region of unchanged copper, or None.
        Outputs:
            A JSON text equal for findings that count as the same.
        """
        if value["type"] == "connection_width" and value.get("severity") == "warning":
            ids = [item.get("uuid") for item in value.get("items", [])]
            measurement = re.search(
                r"\bmin(?:imum)?(?: connection)? width\s+"
                r"([0-9]+(?:\.[0-9]+)?|\.[0-9]+)\s+mm\b",
                value["description"],
            )
            if (
                ids
                and neck_regions
                and measurement
                and Decimal(measurement[1]) <= Decimal(".5")
                and all(uid in neck_regions for uid in ids)
            ):
                regions = {neck_regions[uid] for uid in ids}
                if len(regions) == 1:
                    return json.dumps(
                        (
                            value["type"],
                            value["severity"],
                            "unchanged_region",
                            sorted(regions),
                            value["description"],
                        )
                    )
            nets = set()
            for item in value.get("items", []):
                match = re.search(r"\[([^\]]+)\]", item.get("description", ""))
                if not match:
                    break
                nets.add(match[1])
            else:
                if len(nets) == 1 and nets <= stable_neck_nets:
                    return json.dumps(
                        (
                            value["type"],
                            value["severity"],
                            sorted(nets),
                            value["description"],
                        )
                    )
        return json.dumps(value, sort_keys=True, allow_nan=False)

    @staticmethod
    def introduced(
        before: dict,
        after: dict,
        *,
        stable_neck_nets: frozenset[str] = frozenset(),
        neck_regions: dict[str, str] | None = None,
        include_widths: bool = False,
    ) -> list[dict]:
        """Compare full measurements, not counts that could hide a new short.

        Inputs:
            before, after: Native DRC reports.
            stable_neck_nets: Nets whose neck warnings may match regardless of the
                adjacent item.
            neck_regions: Mapping from uuid to unchanged region, for neck warnings of at
                most 0.5 mm.
            include_widths: Also compare track-width findings.
        Outputs:
            The findings of ``after`` that ``before`` does not account for. Raises
            RuntimeError when the schematic parity or ignored checks changed, and
            ConnectivityRegression when the open connections changed.
        """
        if after["schematic_parity"] != before["schematic_parity"] or after.get(
            "ignored_checks"
        ) != before.get("ignored_checks"):
            raise RuntimeError("Width repair changed parity or ignored checks")

        previous = Counter(
            DrcFindings.finding_key(v, stable_neck_nets, neck_regions)
            for v in before["violations"]
            if v["type"] != "track_width" or include_widths
        )
        result = []
        for finding in after["violations"]:
            if finding["type"] == "track_width" and not include_widths:
                continue
            identifier = DrcFindings.finding_key(
                finding, stable_neck_nets, neck_regions
            )
            if previous[identifier]:
                previous[identifier] -= 1
            else:
                result.append(finding)
        if result:
            return result
        if after["unconnected_items"] != before["unconnected_items"]:
            raise ConnectivityRegression("Width repair changed connectivity")
        return []

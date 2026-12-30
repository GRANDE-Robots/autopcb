"""native_worker.py: run one native KiCad operation on files a product job selected.

The process runs inside KiCad's Python and is started by autopcb.native. It reads
and reports through files only: ``inspect``, ``generate``, ``compare``,
``reference``, ``apply``, ``undo``, ``pair-seed``, ``limits`` and ``rules``. Lengths in reports are mm.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import argparse
from collections import defaultdict
import json
import math
import os
from pathlib import Path
import sys
from xml.etree import ElementTree as ET

import pcbnew as pcb

from core.kicad_sexpr import parse
from core.pcb_io import (
    ProjectSettings,
    assigned_net_classes,
    copper_width,
    enabled_copper_layers,
    quiet_duplicate_image_handlers,
)
from core.compat import strict_zip
from pcb.net_routing.open_ends import OpenEnds


class BoardGeometry:
    """Read a saved board's geometry for comparisons and reports."""

    def __init__(self, source: Path):
        """Load a saved board.

        Inputs:
            source: Board file. Raises ValueError when KiCad cannot load it.
        """
        self.board = pcb.LoadBoard(str(source))
        if self.board is None:
            raise ValueError("KiCad could not load the board")

    @staticmethod
    def point(item) -> list[float]:
        """A KiCad position or size as [x, y] in mm."""
        return [pcb.ToMM(item.x), pcb.ToMM(item.y)]

    def contours(self, polygons) -> list:
        """Polygon rings of a polygon set as lists of [x, y] points in mm.

        Outputs:
            Each outline ring is followed by the rings of its holes.
        """
        rings = []
        for index in range(polygons.OutlineCount()):
            outline = polygons.Outline(index)
            rings.append(
                [self.point(outline.CPoint(i)) for i in range(outline.PointCount())]
            )
            for hole in range(polygons.HoleCount(index)):
                inner = polygons.CHole(index, hole)
                rings.append(
                    [self.point(inner.CPoint(i)) for i in range(inner.PointCount())]
                )
        return rings

    def pad(self, pad, stack) -> dict:
        """One pad's number, net, position and size in mm, contours and drill.

        Inputs:
            pad: KiCad pad.
            stack: Enabled copper layers in stack order.
        Outputs:
            The contours are the pad's copper on the first stack layer it lies on, empty
            when it lies on none. ``hole`` is present for a drilled pad and gives the slot's
            start, end and width in mm.
        """
        layer = next((layer for layer in stack if pad.IsOnLayer(layer)), None)
        result = {
            "number": pad.GetNumber(),
            "net": pad.GetNetname(),
            "at": self.point(pad.GetPosition()),
            "size": self.point(pad.GetSize()),
            "contours": self.contours(pad.GetEffectivePolygon(layer))
            if layer is not None
            else [],
        }
        if pad.GetDrillSize().x > 0:
            hole = pad.GetEffectiveHoleShape()
            result["hole"] = {
                "start": self.point(hole.GetStart()),
                "end": self.point(hole.GetEnd()),
                "width_mm": pcb.ToMM(hole.GetWidth()),
            }
        return result

    def drawn(self, item, layer: int) -> list:
        """Contours in mm of a drawn item on a layer, approximated within 0.01 mm."""
        shape = pcb.SHAPE_POLY_SET()
        item.TransformShapeToPolygon(
            shape, layer, 0, pcb.FromMM(0.01), pcb.ERROR_INSIDE
        )
        shape.Simplify()  # The sides of an unfilled rectangle overlap at its corners.
        return self.contours(shape)

    def track(self, track) -> dict:
        """One track, arc or via with its net, layer, ends, width and length in mm.

        Outputs:
            A via also carries its drill diameter in mm and an arc carries its contours.
        """
        layer = track.GetLayer()
        result = {
            "net": track.GetNetname(),
            "layer": self.board.GetStandardLayerName(layer),
            "start": self.point(track.GetStart()),
            "end": self.point(track.GetEnd()),
            "via": isinstance(track, pcb.PCB_VIA),
            "arc": isinstance(track, pcb.PCB_ARC),
            "width_mm": pcb.ToMM(copper_width(track, layer=layer)),
            "length_mm": pcb.ToMM(track.GetLength()),
        }
        if result["via"]:
            result["drill_mm"] = pcb.ToMM(track.GetDrillValue())
        elif result["arc"]:
            result["contours"] = self.drawn(track, layer)
        return result

    def open_connections(self, items: list) -> list[dict]:
        """The open connections of the board as lines between their nearest ends.

        Inputs:
            items: For each connection, its two ends as KiCad's DRC report lists them.
        Outputs:
            For each connection its ``start`` and ``end`` in mm and its ``label``. They
            coincide when an end is a zone, which has no place of its own, and a
            connection of two zones is left out.
        """
        locate, lines = OpenEnds(self.board), []
        for ends in items:
            if place := locate(ends):
                start, end, _net = place
                lines.append(
                    {
                        "start": self.point(start),
                        "end": self.point(end),
                        "label": " to ".join(end["description"] for end in ends),
                    }
                )
        return lines

    def ordinary_classes(self) -> list[str]:
        """The names of Default and of every net class without a differential pair."""
        pairs = {
            name
            for net in self.board.GetNetsByName().values()
            if self.board.DpCoupledNet(net)
            for name in assigned_net_classes(net)
        }
        names = {str(name) for name in self.board.GetAllNetClasses()}
        return sorted(names - pairs | {"Default"})

    def saved(self) -> dict:
        """The geometry, with what decides whether the board can be routed.

        Outputs:
            ``as_dict`` with ``open_connections``, KiCad's count with the stored copper
            fills, and ``older_format``: whether this KiCad writes a newer file format.
        """
        connections = self.board.GetConnectivity()
        written = self.board.GetFileFormatVersionAtLoad()
        return {
            **self.as_dict(),
            "open_connections": connections.GetUnconnectedCount(False),
            "older_format": written < pcb.SEXPR_BOARD_FILE_VERSION,
        }

    def as_dict(self) -> dict:
        """The board's geometry for comparison and display.

        Outputs:
            Enabled copper layers, net classes without a differential pair, thickness
            and edge bounds in mm, the closed board outline (empty when the edge is not closed), every footprint sorted by
            reference with its position, lock, layer, label position, front silkscreen and
            pads, and every track.
        """
        board = self.board
        edges = board.GetBoardEdgesBoundingBox()
        outline = pcb.SHAPE_POLY_SET()
        closed_outline = board.GetBoardPolygonOutlines(outline, False)
        stack = tuple(board.GetEnabledLayers().CuStack())
        return {
            "copper_layers": enabled_copper_layers(board),
            "net_classes": self.ordinary_classes(),
            "thickness_mm": pcb.ToMM(board.GetDesignSettings().GetBoardThickness()),
            "bounds": [self.point(edges.GetOrigin()), self.point(edges.GetEnd())],
            "outline": self.contours(outline) if closed_outline else [],
            "footprints": [
                {
                    "ref": fp.GetReference(),
                    "at": self.point(fp.GetPosition()),
                    "locked": fp.IsLocked(),
                    "layer": board.GetStandardLayerName(fp.GetLayer()),
                    "label_at": self.point(fp.Reference().GetPosition()),
                    "front_silk": [
                        self.drawn(item, pcb.F_SilkS)
                        for item in fp.GraphicalItems()
                        if item.GetLayer() == pcb.F_SilkS
                        and isinstance(item, pcb.PCB_SHAPE)
                    ],
                    "pads": [self.pad(pad, stack) for pad in fp.Pads()],
                }
                for fp in sorted(
                    board.GetFootprints(), key=lambda fp: fp.GetReference()
                )
            ],
            "tracks": [self.track(track) for track in board.GetTracks()],
        }


class BoardGenerator:
    """Build a native board from an approved proposal and its exported netlist."""

    OFFSET_MM = 20
    DIELECTRIC_MM = {2: [1.53], 4: [0.18, 1.10, 0.18]}

    def __init__(self, path: Path, spec: dict):
        """Remember the board file and the generation spec.

        Inputs:
            path: Board file to create.
            spec: Layer count, exported netlist and footprint library folder, schematic
                links, outline size in mm, components and optional compact outline.
        """
        self.path, self.spec = path, spec

    def write(self) -> None:
        """Write the board file, its project settings and its stackup.

        Outputs:
            None. Raises ValueError for a missing footprint, an invalid footprint
            identifier, a missing schematic connection or pads, or an unknown layer count,
            and RuntimeError when KiCad cannot save the board.
        """
        # KiCad will not save project settings once the board is open.
        ProjectSettings(self.path).write()
        board = pcb.BOARD()
        board.SetFileName(str(self.path))
        board.SetCopperLayerCount(self.spec["layers"])
        nets, assignments = self._nets(board)
        for reference, component in self.spec["components"].items():
            self._place(board, reference, component, nets, assignments)
        self._outline(board)
        if pcb.SaveBoard(str(self.path), board) is False:
            raise RuntimeError("KiCad failed to save the new board")
        self._stackup(enabled_copper_layers(board))

    def _nets(self, board) -> tuple[dict, dict]:
        """Add every net of the exported netlist to the board.

        Outputs:
            The net objects by name, and the net name of each (reference, pin).
        """
        nets, assignments = {}, {}
        for row in ET.parse(self.spec["netlist"]).findall("./nets/net"):
            name = row.attrib["name"]
            nets[name] = pcb.NETINFO_ITEM(board, name)
            board.Add(nets[name])
            for node in row.findall("node"):
                assignments[node.attrib["ref"], node.attrib["pin"]] = name
        return nets, assignments

    def _place(
        self, board, reference: str, component: dict, nets: dict, assignments: dict
    ) -> None:
        """Load one footprint, fill its fields, place it and assign its nets.

        Inputs:
            board: Board being built.
            reference: Reference designator.
            component: Catalog part with footprint, value, manufacturer, MPN, source,
                position, optional side, nets and pins.
            nets: Net objects by name.
            assignments: Net name of each (reference, pin).
        """
        group, footprint = component["footprint"].split(":", 1)
        item = pcb.FootprintLoad(
            str(Path(self.spec["footprints"]) / f"{group}.pretty"), footprint
        )
        if item is None:
            raise ValueError(f"Missing KiCad footprint {group}:{footprint}")
        identifier = pcb.LIB_ID()
        if identifier.Parse(pcb.UTF8(component["footprint"])) != -1:
            raise ValueError(
                f"Invalid KiCad footprint identifier: {component['footprint']}"
            )
        item.SetFPID(identifier)
        item.SetReference(reference)
        item.SetValue(component["value"])
        # At a stock footprint's 1 mm the values of neighbors run into each other.
        item.Value().SetTextSize(pcb.VECTOR2I(pcb.FromMM(0.7), pcb.FromMM(0.7)))
        item.Value().SetTextThickness(pcb.FromMM(0.1))
        for key, value in (
            ("Manufacturer", component["manufacturer"]),
            ("MPN", component["mpn"]),
            ("Datasheet", component["source"]),
        ):
            item.SetField(key, value)
            item.GetField(key).SetVisible(False)
        x, y, angle = component["position"]
        item.SetPosition(
            pcb.VECTOR2I(pcb.FromMM(x + self.OFFSET_MM), pcb.FromMM(y + self.OFFSET_MM))
        )
        item.SetOrientationDegrees(angle)
        native_path = pcb.KIID_PATH()
        for key in self.spec["links"][reference]:
            native_path.append(pcb.KIID(key))
        item.SetPath(native_path)
        board.Add(item)
        if component.get("side", "top") == "bottom":
            item.Flip(item.GetPosition(), pcb.FLIP_DIRECTION_TOP_BOTTOM)
        pads = set()
        for pad in item.Pads():
            number = pad.GetNumber()
            pads.add(number)
            name = assignments.get((reference, number))
            if name is None and component["nets"].get(number) is not None:
                raise ValueError(
                    f"Missing schematic connection for {reference}.{number}"
                )
            if name is not None:
                pad.SetNet(nets[name])
        if not set(component["pins"]) <= pads:
            raise ValueError(
                f"Missing footprint pads for {reference}: {sorted(set(component['pins']) - pads)}"
            )

    def _fit_outline(self, board, outline):
        """Fit the compact outline around the placed footprints.

        Inputs:
            board: Board with every footprint placed.
            outline: Compact outline limits and movable groups in mm.
        Outputs:
            Width and height in mm. Footprints of the movable groups are moved on the
            board. Raises ValueError when no tested placement fits.
        """
        from autopcb.placement import Envelope, OutlineFitter

        origin = pcb.FromMM(self.OFFSET_MM)
        envelopes = {}
        for fp in board.GetFootprints():
            # Body drawings, pads and courtyards plus the markings physically printed on the board.
            box = fp.GetBoundingBox(False, False)
            for item in (*fp.GetFields(), *fp.GraphicalItems()):
                if item.GetLayer() in (pcb.F_SilkS, pcb.B_SilkS) and (
                    not isinstance(item, pcb.PCB_FIELD) or item.IsVisible()
                ):
                    box.Merge(item.GetBoundingBox())
            for pad in fp.Pads():
                if pad.GetDrillSize().x > 0:
                    box.Merge(pad.GetEffectiveHoleShape().BBox())
            envelopes[fp.GetReference()] = Envelope(
                (box.GetLeft() - origin, box.GetTop() - origin),
                (box.GetRight() - origin, box.GetBottom() - origin),
            )
        size, offsets = OutlineFitter(
            envelopes,
            outline["movable_groups"],
            tuple(map(pcb.FromMM, outline["minimum_mm"])),
            tuple(map(pcb.FromMM, self.spec["size_mm"])),
            max(
                pcb.FromMM(outline["margin_mm"]),
                board.GetDesignSettings().m_CopperEdgeClearance,
            ),
        ).fit()
        width, height = map(pcb.ToMM, size)
        for fp in board.GetFootprints():
            if fp.GetReference() in offsets:
                fp.Move(pcb.VECTOR2I(*offsets[fp.GetReference()]))
        return width, height

    def _outline(self, board) -> None:
        """Draw the rectangular Edge.Cuts outline, fitted or at the catalog size."""
        outline = self.spec.get("compact_outline")
        width, height = (
            self._fit_outline(board, outline) if outline else self.spec["size_mm"]
        )
        low = self.OFFSET_MM
        corners = [
            (low, low),
            (low + width, low),
            (low + width, low + height),
            (low, low + height),
        ]
        for start, end in strict_zip(corners, corners[1:] + corners[:1]):
            line = pcb.PCB_SHAPE()
            line.SetShape(pcb.SHAPE_T_SEGMENT)
            line.SetLayer(pcb.Edge_Cuts)
            line.SetWidth(pcb.FromMM(0.05))
            line.SetStart(pcb.VECTOR2I(*(pcb.FromMM(n) for n in start)))
            line.SetEnd(pcb.VECTOR2I(*(pcb.FromMM(n) for n in end)))
            board.Add(line)

    def _stackup(self, copper: tuple[str, ...]) -> None:
        """Write an explicit stackup into the saved board's setup.

        Inputs:
            copper: Enabled copper layer names.
        Outputs:
            None. Raises ValueError when the catalog has no stack model for the layer count.
        """
        # KiCad 10's descriptor is opaque in SWIG. Write the native setup
        # explicitly so validation and later edits keep the same layer model.
        dielectric = self.DIELECTRIC_MM.get(len(copper))
        if dielectric is None:
            raise ValueError(
                "The catalog lacks a stack model for the requested layer count"
            )
        layers = []
        for index, layer in enumerate(copper):
            layers.append(f'(layer "{layer}" (type "copper") (thickness 0.035))')
            if index < len(dielectric):
                layers.append(
                    f'(layer "dielectric {index + 1}" (type "core") (thickness {dielectric[index]})'
                    ' (material "FR4") (epsilon_r 4.3) (loss_tangent 0.02))'
                )
        text = self.path.read_text(encoding="utf-8")
        marker = parse(text).children("setup")[0].start + len("(setup")
        self.path.write_bytes(
            (
                text[:marker]
                + "\n\t\t(stackup\n\t\t\t"
                + "\n\t\t\t".join(layers)
                + "\n\t\t)\n"
                + text[marker:]
            ).encode("utf-8")
        )


class ReferenceScreen:
    """Sample return copper under each declared differential pair."""

    STEP_MM = 0.1

    def __init__(self, entry: Path):
        """Open the project's saved board.

        Inputs:
            entry: Native project entry. Raises ValueError when KiCad cannot reopen the
                board.
        """
        from core.project import ProjectPaths

        self.paths = ProjectPaths(entry)
        self.board = pcb.LoadBoard(str(self.paths.board))
        if self.board is None:
            raise ValueError(
                "KiCad could not reopen the board for reference-copper checks"
            )

    def _scope(self, names: set[str]) -> tuple[list, str | None]:
        """Return the declared pairs and their reference net, or raise the blocker."""
        from core.project import ProjectProfile
        from pcb.net_routing.reference import high_speed_nets

        pairs = ProjectProfile.declared_pairs(self.paths.root, names)
        if pairs is None:
            raise ValueError(
                "Review the high-speed scope and record an explicit pair list in the project profile."
            )
        critical = {name for pair in pairs for name in pair}
        settings = (
            self.paths.settings.read_bytes() if self.paths.settings.is_file() else b"{}"
        )
        if "net_settings" in json.loads(settings.decode("utf-8-sig")):
            omitted = high_speed_nets(settings, names) - critical
            if omitted:
                raise ValueError(
                    "Reviewed scope omits nets assigned to native high-speed classes: "
                    + ", ".join(sorted(omitted))
                )
        if not pairs:
            return pairs, None
        configured = ProjectProfile.read(self.paths.root).get("reference_net", "GND")
        if not isinstance(configured, str) or not configured:
            raise ValueError("Choose a native reference net in the project profile.")
        matches = names & {configured, "/" + configured}
        if len(matches) != 1 or matches & critical:
            raise ValueError(
                "Reference net is missing, ambiguous, or assigned to a signal pair."
            )
        return pairs, matches.pop()

    @staticmethod
    def gap_spans(
        track, through_pads, signal_layer: int, reference_layer: int
    ) -> list[dict]:
        """Describe the runs of a track that lack sampled reference copper.

        Inputs:
            track: A sampled reference track.
            through_pads: Through-hole pads of the track's net.
            signal_layer: KiCad ID of the track's layer.
            reference_layer: KiCad ID of the reference layer.
        Outputs:
            One record per run with its first and last sample distance along the track and
            its position in mm, its missing sample count, and the through-hole pads at an
            end where the run starts at the pad edge.
        """
        x0, y0, x1, y1, _ = track.geometry
        last_station = len(track.samples) // 3 - 1
        spacing = math.hypot(pcb.ToMM(x1 - x0), pcb.ToMM(y1 - y0)) / max(
            1, last_station
        )
        spans = []
        for run in track.missing_runs():
            terminals = set()
            for station, point in (
                (0, pcb.VECTOR2I(x0, y0)),
                (last_station, pcb.VECTOR2I(x1, y1)),
            ):
                # A launch gap starts at the pad edge: every station before it lies in the pad.
                between = (
                    range(station, run.first_station)
                    if station < run.first_station
                    else range(run.last_station + 1, station + 1)
                )
                if any(not track.samples[3 * index + 1][3] for index in between):
                    continue
                for pad in through_pads:
                    if (
                        pad.IsOnLayer(signal_layer)
                        and pad.IsOnLayer(reference_layer)
                        and pad.GetBoundingBox().Contains(point)
                        and pad.GetEffectivePolygon(signal_layer).Contains(point)
                    ):
                        terminals.add(
                            (pad.GetParentFootprint().GetReference(), pad.GetNumber())
                        )
            x, y = run.position
            spans.append(
                {
                    "first_sample_mm": round(run.first_station * spacing, 6),
                    "last_sample_mm": round(run.last_station * spacing, 6),
                    "position_mm": {"x": pcb.ToMM(x), "y": pcb.ToMM(y)},
                    "missing_samples": run.missing_samples,
                    "endpoint_pads": [
                        {"reference": ref, "pad": pin} for ref, pin in sorted(terminals)
                    ],
                }
            )
        return spans

    @classmethod
    def _gap(cls, track, pads, signal_layer, reference_layer):
        """Summarize a track's reference gaps.

        Outputs:
            The unreferenced length in mm, the launch pad as ``REF.PIN`` when exactly one
            pad starts the gaps (otherwise None), the gap spans and their positions.
        """
        spans = cls.gap_spans(track, pads, signal_layer, reference_layer)
        x0, y0, x1, y1, _ = track.geometry
        length = math.hypot(pcb.ToMM(x1 - x0), pcb.ToMM(y1 - y0))
        last = len(track.samples) // 3 - 1
        spacing = length / max(1, last)
        # End stations represent half a sample interval inside the trace.
        sampled_length = sum(
            min(length, span["last_sample_mm"] + spacing / 2)
            - max(0.0, span["first_sample_mm"] - spacing / 2)
            for span in spans
        )
        launches = {
            pad["reference"] + "." + pad["pad"]
            for span in spans
            for pad in span["endpoint_pads"]
        }
        return {
            "unreferenced_mm": round(sampled_length, 3),
            "launch": next(iter(launches)) if len(launches) == 1 else None,
            "gap_spans": spans,
            "positions_mm": [span["position_mm"] for span in spans],
        }

    def run(self) -> dict:
        """Screen the return copper under every declared pair.

        Outputs:
            A record with its status (``blocked``, ``not_applicable``, ``needs_review`` or
            ``sampled``), electrically_verified False, the length, widths, segment and
            via count of each pair member, the findings, the blockers, the reference net
            and the sampling step in mm.
        """
        from pcb.net_routing.reference import sample_reference

        board = self.board
        result = {
            "schema_version": 1,
            "status": "blocked",
            "electrically_verified": False,
            "pairs": [],
            "findings": [],
            "blockers": [],
        }
        names = {str(name) for name in board.GetNetsByName() if str(name)}
        try:
            pairs, ground = self._scope(names)
        except ValueError as error:
            result["blockers"].append(str(error))
            return result
        if not pairs:
            return {**result, "status": "not_applicable"}
        critical = {name for pair in pairs for name in pair}
        sample = sample_reference(board, critical, reference_net=ground)
        covered_by_id = {track.item_id: track for track in sample.tracks}
        with_reference = {
            track.net
            for track in sample.tracks
            if any(value[2] for value in track.samples)
        }
        metrics = {
            name: {
                "net": name,
                "trace_length_mm": 0.0,
                "widths_mm_by_layer": defaultdict(set),
                "segments": 0,
                "vias": 0,
            }
            for name in critical
        }
        through_pads = defaultdict(list)
        for pad in board.GetPads():
            if (
                pad.GetNetname() in critical
                and pad.GetAttribute() == pcb.PAD_ATTRIB_PTH
            ):
                through_pads[pad.GetNetname()].append(pad)
        for item in board.GetTracks():
            name = str(item.GetNetname())
            if name not in critical:
                continue
            item_id = item.m_Uuid.AsString()
            position = BoardGeometry.point(item.GetPosition())
            layer = str(board.GetStandardLayerName(item.GetLayer()))
            covered = covered_by_id.get(item_id)
            measured = metrics[name]
            if isinstance(item, pcb.PCB_VIA):
                measured["vias"] += 1
                kind = "via_transition"
            else:
                measured["segments"] += 1
                measured["trace_length_mm"] += pcb.ToMM(item.GetLength())
                measured["widths_mm_by_layer"][layer].add(pcb.ToMM(copper_width(item)))
                if covered is None:
                    kind = "unsupported_trace"
                elif covered.missing_samples or not covered.continuous_polygon:
                    kind = "sampled_reference_gap"
                else:
                    continue
            result["findings"].append(
                {
                    "id": f"{kind}/{item_id}",
                    "type": kind,
                    "net": name,
                    "signal_layer": layer,
                    "reference_layer": covered.reference_layer if covered else None,
                    "missing_samples": covered.missing_samples if covered else None,
                    "continuous_polygon": covered.continuous_polygon
                    if covered
                    else None,
                    "positions_mm": [{"x": position[0], "y": position[1]}],
                    **(
                        self._gap(
                            covered,
                            through_pads[name],
                            item.GetLayer(),
                            board.GetLayerID(covered.reference_layer),
                        )
                        if kind == "sampled_reference_gap"
                        else {}
                    ),
                }
            )
        for row in metrics.values():
            row["trace_length_mm"] = round(row["trace_length_mm"], 6)
            row["widths_mm_by_layer"] = {
                layer: sorted(widths)
                for layer, widths in row["widths_mm_by_layer"].items()
            }
            if not row["segments"]:
                result["blockers"].append(
                    f"{row['net']} has no routed traces to screen."
                )
            elif row["net"] not in with_reference:
                result["blockers"].append(
                    f"No adjacent reference copper was sampled under {row['net']}."
                )
        result["blockers"].sort()
        result["pairs"] = [
            {"positive": metrics[p], "negative": metrics[n]} for p, n in pairs
        ]
        result["findings"].sort(key=lambda item: item["id"])
        result.update(reference_net=ground, sampling_step_mm=self.STEP_MM)
        if not result["blockers"]:
            result["status"] = "needs_review" if result["findings"] else "sampled"
        return result


class PreviewComparison:
    """Inspect the saved board and a stored routing preview side by side."""

    def __init__(self, entry: Path, run_id: str):
        """Remember the project entry and the preview to compare.

        Inputs:
            entry: Native project entry.
            run_id: ID of a stored routing preview.
        """
        self.entry, self.run_id = entry, run_id

    def run(self) -> dict:
        """Rebuild the stored preview's board and read both boards' geometry.

        Outputs:
            The geometry of the saved board (before) and of the preview (after) with its
            connections that are still ``open``, the parts that the preview moves, the
            pairs of nets that it draws side by side and those that it draws as ordinary
            tracks, the custom rules that the search left to KiCad's check, its
            ``policy_notes`` and ``blocked_nets``, and what the run ``measured``: the
            number of its ``open_connections``, the search time so far in ``seconds``
            and, once a round has ended, the ``errors`` and ``warnings`` that KiCad's
            board check found before and after, apart from open connections. Raises
            ValueError when the run record is invalid.
        """
        from autopcb.layout import Layout
        from core.paths import asset_root, config_path, stored_result
        from core.project import ProjectPaths
        from pcb.policy_reader import read_config
        from pcb.move_scope import moved_parts
        from pcb.net_routing.controller import decode_checkpoint
        from pcb.net_routing.coupled_pairs import drawn_pairs
        from pcb.net_routing.native import Snapshot
        from pcb.net_routing.run_sources import _source_hashes
        from pcb.pair_tracks import pair_tracks

        paths = ProjectPaths(self.entry)
        state = json.loads(
            stored_result(
                paths.root, "autoroute", f"{Layout.check_id(self.run_id)}.json"
            ).read_text(encoding="utf-8")
        )
        if state.get("schema") != 1 or state.get("run_id") != self.run_id:
            raise ValueError("Invalid layout preview record")
        _, policy = read_config(config_path(paths.root, "autopcb.json"))
        with Snapshot(paths.board) as baseline:
            candidate = decode_checkpoint(
                state["checkpoint"],
                _source_hashes(baseline, paths.root, asset_root(paths.root)),
                baseline.tool_hashes,
                policy,
            )
            before = BoardGeometry(baseline.board_path).as_dict()
            baseline.board_path.write_bytes(candidate)
            preview = BoardGeometry(baseline.board_path)
            after = {
                **preview.as_dict(),
                "open": preview.open_connections(state.get("open_items", [])),
            }
            boards = baseline.original, candidate
            moved = moved_parts(*boards)
            pairs = pair_tracks(*boards, drawn_pairs(state))
        measured = {
            "open_connections": state["best_preview_opens"],
            "seconds": state["elapsed_seconds"],
        }
        if samples := state.get("progress_samples"):
            for name in ("errors", "warnings"):
                measured[name] = [samples[index][f"other_{name}"] for index in (0, -1)]
        return {
            "before": before,
            "after": after,
            "moved_parts": moved,
            "pairs_side_by_side": [
                pair["nets"] for pair in state.get("coupled_pairs", ()) if pair["legs"]
            ],
            "pairs_as_tracks": pairs,
            "rules_left_to_kicad": state.get("rules_left_to_kicad", []),
            "policy_notes": state.get("policy_notes", []),
            "blocked_nets": state.get("blocked_nets", {}),
            "measured": measured,
        }


class PlacementLimits:
    """Proves what no route can do while every part of a board stays put."""

    def __init__(self, board: Path, policy: str | None):
        """``policy`` is the routing policy file, or None for the engine's defaults."""
        self.board = board
        self.policy = (
            json.loads(Path(policy).read_text(encoding="utf-8-sig")) if policy else {}
        )

    def run(self) -> dict:
        """Judge each net alone, then the nets that share a bottleneck.

        Outputs:
            ``routability``, the nets with no path as placed, and ``cuts``, the
            bottlenecks too narrow for the nets that must cross them.
        """
        from pcb.board_cuts import BoardCuts
        from pcb.routability import Routability

        return {
            name: proof(
                pcb.LoadBoard(str(self.board)),
                policy=self.policy,
                critical_nets=self.policy.get("exclude_nets", ()),
            ).report()
            for name, proof in (("routability", Routability), ("cuts", BoardCuts))
        }


class UnreadRules:
    """Tells whether KiCad can read the custom rules of a board."""

    def __init__(self, board: Path):
        """Remember the board file, which has its rules file beside it."""
        self.board = board

    def run(self) -> dict:
        """The ``blocker``: why KiCad's check leaves out all rules, or None."""
        import pcbnew

        from pcb.net_routing.rules_check import check_rules

        try:
            check_rules(
                pcbnew.LoadBoard(str(self.board)), self.board.with_suffix(".kicad_dru")
            )
        except ValueError as error:
            return {"blocker": str(error)}
        return {"blocker": None}


class NativeWorker:
    """Run one native operation on files a product job selected."""

    OPERATIONS = (
        "inspect",
        "generate",
        "compare",
        "reference",
        "apply",
        "undo",
        "pair-seed",
        "limits",
        "rules",
    )

    def __init__(self, argv: list[str] | None = None):
        """Read the operation, board, record and optional argument.

        Inputs:
            argv: Arguments to parse; the process arguments when None.
        """
        parser = argparse.ArgumentParser()
        parser.add_argument("operation", choices=self.OPERATIONS)
        parser.add_argument("board", type=Path)
        parser.add_argument("record", type=Path)
        parser.add_argument("argument", nargs="?")
        self.args = parser.parse_args(argv)

    def _result(self) -> dict | None:
        """Run the chosen operation.

        Outputs:
            The record to write, or None for ``generate``, which writes the board itself.
        """
        args = self.args
        if args.operation == "inspect":
            geometry = BoardGeometry(args.board).saved()
            if args.argument:
                from autopcb.kept_preview import KeptPreview
                from core.paths import ProjectStorage
                from core.project import ENTRY_ENV, ProjectPaths

                # The board is a private copy; the runs are those of the project.
                paths = ProjectPaths(Path(args.argument))
                os.environ[ENTRY_ENV] = str(paths.entry)
                storage = ProjectStorage.bound(paths.root)
                geometry["kept_preview"] = KeptPreview(paths, storage)()
            return geometry
        if args.operation == "reference":
            return ReferenceScreen(args.board).run()
        if args.operation == "pair-seed":
            from autopcb.pair_seed import PairSeed

            return PairSeed.run(
                args.board, json.loads(Path(args.argument).read_text(encoding="utf-8"))
            )
        if args.operation == "limits":
            return PlacementLimits(args.board, args.argument).run()
        if args.operation == "rules":
            return UnreadRules(args.board).run()
        if args.operation == "compare":
            return PreviewComparison(args.board, args.argument).run()
        if args.operation in ("apply", "undo"):
            from autopcb.layout import Layout
            from core.project import ENTRY_ENV, ProjectPaths
            from pcb.net_routing.undo_apply import undo_apply
            from pcb.net_routing.working_save import save_working

            paths = ProjectPaths(args.board)
            os.environ[ENTRY_ENV] = str(paths.entry)
            if args.operation == "undo":
                return undo_apply(paths.root, args.argument)
            return save_working(
                paths.root,
                Layout.check_id(args.argument),
                apply=True,
                progress=lambda _message: None,
            )
        BoardGenerator(
            args.board, json.loads(args.record.read_text(encoding="utf-8"))
        ).write()
        return None

    def run(self) -> int:
        """Run the operation and write its record.

        Outputs:
            Exit status 0, or 1 with the reason on standard error when the operation
            refused. The record file is written when the operation returned one, and with
            the ``error`` of a refusal, except for ``generate``, which reads it.
        """
        try:
            with quiet_duplicate_image_handlers():
                result = self._result()
        except (OSError, RuntimeError, ValueError) as error:
            print(error, file=sys.stderr)
            if self.args.operation != "generate":
                self._write({"error": str(error)})
            return 1
        if result is not None:
            self._write(result)
        return 0

    def _write(self, record: dict) -> None:
        """Write the record file."""
        self.args.record.write_text(
            json.dumps(record, allow_nan=False), encoding="utf-8"
        )


if __name__ == "__main__":
    raise SystemExit(NativeWorker().run())

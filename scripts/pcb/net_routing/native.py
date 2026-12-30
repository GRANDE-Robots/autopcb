"""native.py: stable native inputs, physical copper islands and guarded placement
trials.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from core.project import native_path, share_libraries

from collections.abc import Set
import itertools
import math
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path

from core.kicad_campaign import CampaignPlanner
from core.paths import config_path, data_path, support_input_name
from core.pcb_io import copper_width
from pcb.footprint_pose import native_pose_change
from pcb.move_scope import MoveScope
from pcb.route_constraints import ExistingVia
from pcb.route_native import read_native_obstacles
from pcb.grid.copper import PadCopper, PadShape, Segment
from pcb.grid.points import Point
from pcb.grid.units import mm
from pcb.route_validation import (
    RouteContract,
    _copy_inputs,
    _inputs,
    _tool_inputs,
)
from pcb.net_routing.geometry import branch_sites
from pcb.net_routing.model import Budget, Island, Net, Site
from pcb.net_routing.pour_pieces import PourPieces
from core.compat import file_sha256, strict_zip


sha = file_sha256


class Snapshot:
    """Copy once; detect changed sources, dependency inventory and planner code."""

    def __init__(self, source: Path):
        """Name the board to snapshot.

        Inputs:
            source: path of the saved KiCad PCB to snapshot.
        """
        self.source = source.resolve()
        self._temporary = None

    def files(self) -> tuple[Path, ...]:
        """Source files the routing result depends on.

        Outputs:
            The board's audit inputs, its schematic, and the AutoPCB configuration and
            data files that exist, sorted.
        """
        files = set(_inputs(self.source))
        schematic = self.source.with_suffix(".kicad_sch")
        if schematic.is_file():
            files.add(schematic)
        project = self.source.parent
        support = (
            config_path(project, "autopcb.json"),
            data_path(project, "POWER_LOAD_BUDGET.csv"),
            data_path(project, "STACKUP_CURRENT.json"),
        )
        files.update(path for path in support if path.is_file())
        return tuple(sorted(files))

    def input_name(self, path: Path) -> Path:
        """Relative name under which a source file is stored in the snapshot."""
        return support_input_name(self.source.parent, path)

    @staticmethod
    def tools() -> dict[str, str]:
        """SHA-256 digests of the routing tool sources.

        Outputs:
            The validation tool digests plus every net_routing module, keyed by path
            relative to the scripts folder.
        """
        result = _tool_inputs()
        scripts = Path(__file__).resolve().parents[2]
        for path in sorted(Path(__file__).parent.glob("*.py")):
            result[path.relative_to(scripts).as_posix()] = sha(path)
        return result

    def __enter__(self) -> Snapshot:
        """Copy the inputs into a disposable folder.

        Outputs:
            The snapshot, with fingerprints, tool_hashes, directory, board_path,
            original and copies set. Copies holds the digest of each copied file, which
            for a library table can differ from its source. Raises ValueError unless the source is a saved .kicad_pcb
            or when two sources would share a name, and RuntimeError when a source
            changes while it is copied.
        """
        if not self.source.is_file() or self.source.suffix.lower() != ".kicad_pcb":
            raise ValueError("board_snapshot must name a saved KiCad PCB")
        self.fingerprints = {p: sha(p) for p in self.files()}
        self.tool_hashes = self.tools()
        self._temporary = tempfile.TemporaryDirectory(prefix="autopcb-net-plan-")
        self.directory = Path(self._temporary.name)
        self.board_path = self.directory / self.source.name
        try:
            names = {path: self.input_name(path) for path in self.fingerprints}
            if len(set(names.values())) != len(names):
                raise ValueError("Native snapshot has two sources for the same file")
            _copy_inputs(
                list(self.fingerprints), self.source, self.directory, names=names
            )
            for path, digest in self.fingerprints.items():
                copied = self.directory / names[path]
                if sha(copied) != digest:
                    raise RuntimeError(
                        "A source changed while copying the routing snapshot"
                    )
            share_libraries(self.directory, self.source.parent)
            self.copies = {
                path: sha(self.directory / name) for path, name in names.items()
            }
            self.original = self.board_path.read_bytes()
            self.check()
        except BaseException:
            self._temporary.cleanup()
            raise
        return self

    def check(self) -> None:
        """Raise RuntimeError when a source file or a tool differs from its digest at
        entry."""
        if {
            p: sha(p) for p in self.files()
        } != self.fingerprints or self.tools() != self.tool_hashes:
            raise RuntimeError(
                "Routing sources or tools changed; discard this result and retry"
            )

    def __exit__(self, exc_type, exc, traceback):
        """Re-check the sources after a clean run, then always delete the disposable
        folder."""
        try:
            if exc_type is None:
                self.check()
        finally:
            self._temporary.cleanup()


@dataclass(frozen=True)
class NativeNet:
    """The native copper of one net.

    Inputs:
        net: the net with its islands and existing segments.
        tracks: (segment, width in nm) for every straight track.
        vias: the net's existing vias.
        unsupported_copper: True when the net has arcs.
    """

    net: Net
    tracks: tuple[tuple[Segment, int], ...]
    vias: tuple[ExistingVia, ...]
    unsupported_copper: bool


class BoardLoader:
    """Loads a saved board into memory with its connectivity built."""

    def __call__(self, path: Path, *, refill_zones: bool = False):
        """Load a board file.

        Inputs:
            path: .kicad_pcb file.
            refill_zones: when True the zones are refilled in memory; otherwise their
                saved fills are cleared.
        Outputs:
            The board with built connectivity. Raises ValueError when KiCad cannot
            load it and RuntimeError when the refill fails.
        """
        import pcbnew

        board = pcbnew.LoadBoard(str(path))
        if board is None:
            raise ValueError("KiCad could not load the disposable PCB")
        if refill_zones and any(not zone.GetIsRuleArea() for zone in board.Zones()):
            # Recompute rather than trusting the saved fill cache. This board is
            # in memory only; the independent closing check refills again.
            board.GetConnectivity().Build(board)
            if not pcbnew.ZONE_FILLER(board).Fill(board.Zones()):
                raise RuntimeError("KiCad could not refill temporary copper zones")
        elif not refill_zones:
            # Removing populated zones can invalidate SWIG wrappers in KiCad 10.
            # Clear only the in-memory fill; retain zone object ownership.
            for zone in list(board.Zones()):
                if not zone.GetIsRuleArea():
                    zone.UnFill()
        board.GetConnectivity().Build(board)
        return board


load_board = BoardLoader()


class ZoneAccessSites:
    """Adds access sites on filled zones to the copper islands that touch them."""

    def __call__(
        self,
        board,
        name: str,
        layers: tuple[str, ...],
        islands,
        pad_sites,
        budget,
        via_margin: int,
        *,
        contacts=(),
        sample: bool = True,
    ):
        """Sample plane sites bound to existing copper in the same filled polygon."""
        import pcbnew

        pads_at = {}
        layer_ids = {layer: board.GetLayerID(layer) for layer in layers}
        for pad in board.GetPads():
            if pad.GetNetname() == name:
                for at in {place.point for place in pad_places(pad, layer_ids)}:
                    pads_at.setdefault(at, []).append(pad)
        additions = [dict(island.zone_anchors) for island in islands]
        offsets = tuple(
            (mm(dx), mm(dy))
            for dx, dy in (
                (0.6, 0),
                (-0.6, 0),
                (0, 0.6),
                (0, -0.6),
                (1.2, 0),
                (-1.2, 0),
                (0, 1.2),
                (0, -1.2),
                (0.6, 0.6),
                (0.6, -0.6),
                (-0.6, 0.6),
                (-0.6, -0.6),
            )
        )
        for zone in board.Zones():
            if zone.GetIsRuleArea() or zone.GetNetname() != name:
                continue
            for layer, layer_id in layer_ids.items():
                if not zone.IsOnLayer(layer_id):
                    continue
                polygon = zone.GetFilledPolysList(layer_id)
                for outline in range(polygon.OutlineCount()):
                    if budget is not None:
                        budget.check()
                    owners = []
                    for index, island in enumerate(islands):
                        virtual = {site for site, _ in island.zone_anchors}
                        physical = tuple(
                            site
                            for site in island.sites
                            if site not in virtual
                            and site.layer == layer
                            and polygon.Contains(
                                pcbnew.VECTOR2I(site.point.x, site.point.y), outline
                            )
                        )
                        if physical:
                            owners.append((index, physical))
                    if len(owners) != 1:
                        continue
                    owner, physical = owners[0]
                    for contact in contacts:
                        if contact.layer != layer or not polygon.Contains(
                            pcbnew.VECTOR2I(contact.point.x, contact.point.y), outline
                        ):
                            continue
                        if (
                            contact in islands[owner].sites
                            or contact in additions[owner]
                        ):
                            continue
                        additions[owner][contact] = min(
                            physical,
                            key=lambda site: (
                                (site.point.x - contact.point.x) ** 2
                                + (site.point.y - contact.point.y) ** 2,
                                site.key,
                            ),
                        )
                    if not sample:
                        continue
                    for index, island in enumerate(islands):
                        if index == owner:
                            continue
                        centers = sorted(
                            island.sites,
                            key=lambda site: (
                                site not in pad_sites,
                                site.key,
                            ),
                        )[:2]
                        added = 0
                        for center in centers:
                            for dx, dy in offsets:
                                point = Point(center.point.x + dx, center.point.y + dy)
                                position = pcbnew.VECTOR2I(point.x, point.y)
                                if via_margin and any(
                                    pad.HitTest(position, via_margin)
                                    for pad in pads_at.get(center.point, ())
                                ):
                                    continue
                                if not polygon.Contains(position, outline):
                                    continue
                                virtual = Site(point, layer)
                                if (
                                    virtual in islands[owner].sites
                                    or virtual in additions[owner]
                                ):
                                    continue
                                anchor = min(
                                    physical,
                                    key=lambda site: (
                                        (site.point.x - point.x) ** 2
                                        + (site.point.y - point.y) ** 2,
                                        site.key,
                                    ),
                                )
                                additions[owner][virtual] = anchor
                                added += 1
                                if added >= 12:
                                    break
                            if added >= 12:
                                break
        return tuple(
            replace(
                island,
                sites=tuple(
                    sorted(
                        set(island.sites) | set(additions[index]),
                        key=lambda site: site.key,
                    )
                ),
                zone_anchors=tuple(
                    sorted(additions[index].items(), key=lambda pair: pair[0].key)
                ),
            )
            for index, island in enumerate(islands)
        )


zone_access_sites = ZoneAccessSites()


class PadPlaces:
    """Finds the places on a pad where a track may end."""

    MORE = 2

    def __call__(self, pad, layers: dict[str, int]) -> tuple[Site, ...]:
        """Find the places on each layer that the pad is on.

        Inputs:
            pad: native pad.
            layers: native layer identifiers by copper layer name.
        Outputs:
            The pad's position. On a pad of custom shape also up to two sampled places on
            its copper, far from the position, each other and the part's pads of other
            nets: the position of a solder jumper's pad lies close to the next pad. A
            thin shape may have none.
        """
        import pcbnew

        at, result = pad.GetPosition(), []
        for name, layer in layers.items():
            if not pad.IsOnLayer(layer):
                continue
            chosen = [(int(at.x), int(at.y))]
            # An unused inner layer keeps no more than the barrel of the hole.
            if pad.GetShape(layer) == pcbnew.PAD_SHAPE_CUSTOM and pad.FlashLayer(layer):
                copper = pad.GetEffectivePolygon(layer, pcbnew.ERROR_INSIDE)
                others = [
                    other.GetEffectivePolygon(layer, pcbnew.ERROR_OUTSIDE)
                    for other in pad.GetParentFootprint().Pads()
                    if other.IsOnLayer(layer) and other.GetNetCode() != pad.GetNetCode()
                ]
                box = copper.BBox()
                samples = {
                    (
                        int(box.GetX() + box.GetWidth() * column // 6),
                        int(box.GetY() + box.GetHeight() * row // 6),
                    )
                    for column, row in itertools.product((1, 3, 5), repeat=2)
                }
                room = {
                    place: math.sqrt(
                        min(
                            (
                                other.SquaredDistance(pcbnew.VECTOR2I(*place))
                                for other in others
                            ),
                            default=math.inf,
                        )
                    )
                    for place in samples
                    if copper.Contains(pcbnew.VECTOR2I(*place)) and place not in chosen
                }
                while room and len(chosen) <= self.MORE:
                    farthest = max(
                        room,
                        key=lambda place: (
                            min(room[place], *(math.dist(place, p) for p in chosen)),
                            place,
                        ),
                    )
                    del room[farthest]
                    chosen.append(farthest)
            result.extend(Site(Point(*place), name) for place in chosen)
        return tuple(result)


pad_places = PadPlaces()


class PadShapes:
    """Reads the copper of a pad as rounded rectangles, one per routing layer."""

    def __call__(self, pad, layers: dict[str, int]) -> tuple[PadShape, ...]:
        """Describe a pad's copper.

        Inputs:
            pad: native pad.
            layers: native layer identifiers by copper layer name.
        Outputs:
            One shape for each layer on which the pad is a rectangle, rounded
            rectangle, oval or circle without offset; empty when the pad is rotated off
            0 or 90 degrees.
        """
        import pcbnew

        angle = pad.GetOrientationDegrees() % 180
        if angle not in (0, 90):
            return ()
        at, result = pad.GetPosition(), []
        for name, layer in layers.items():
            offset, size, shape = (
                pad.GetOffset(layer),
                pad.GetSize(layer),
                pad.GetShape(layer),
            )
            if not pad.IsOnLayer(layer) or offset.x or offset.y:
                continue
            dx, dy = int(size.x) // 2, int(size.y) // 2
            if angle:
                dx, dy = dy, dx
            if shape == pcbnew.PAD_SHAPE_RECT:
                radius = 0
            elif shape == pcbnew.PAD_SHAPE_ROUNDRECT:
                radius = int(pad.GetRoundRectCornerRadius(layer))
            elif shape in (pcbnew.PAD_SHAPE_OVAL, pcbnew.PAD_SHAPE_CIRCLE):
                radius = min(dx, dy)
            else:
                continue
            x, y = int(at.x), int(at.y)
            result.append(PadShape(name, x - dx, y - dy, x + dx, y + dy, radius))
        return tuple(result)


pad_shapes = PadShapes()


class NativeNetDiscovery:
    """Reads one net's copper islands, tracks and vias from a native board."""

    def __call__(
        self,
        board,
        name: str,
        layers: tuple[str, ...],
        budget: Budget,
        *,
        include_zone_access: bool = False,
        zone_via_margin: int = 0,
        lone_pads: bool | None = None,
    ) -> NativeNet:
        """Find a net's islands and copper.

        Inputs:
            board: native board.
            name: net name.
            layers: copper layers routes may use.
            budget: search budget, checked between islands.
            include_zone_access: also sample access sites on filled zones.
            zone_via_margin: clearance in nm kept around pads at sampled zone sites.
            lone_pads: reach a pad that is alone on a piece of a pour only on the layer
                of the piece, when the piece has a place as far as the margin from other
                copper; None does so together with ``include_zone_access``.
        Outputs:
            The NativeNet. Raises ValueError for an unknown or unconnected net, a
            margin that is not a nonnegative integer, layers not enabled on the board,
            a net without pads, or an island without an access site on the layers.
        """
        import pcbnew

        if not name or name.startswith("unconnected-") or board.FindNet(name) is None:
            raise ValueError(f"Unknown or intentionally unconnected net: {name}")
        if (
            isinstance(zone_via_margin, bool)
            or not isinstance(zone_via_margin, int)
            or zone_via_margin < 0
        ):
            raise ValueError("zone_via_margin must be a nonnegative integer")
        layer_ids = {
            board.GetStandardLayerName(layer): layer
            for layer in board.GetEnabledLayers().CuStack()
        }
        if not set(layers) <= layer_ids.keys():
            raise ValueError(
                "Requested routing layers are not enabled on the saved board"
            )
        pads = {
            p.m_Uuid.AsString(): p for p in board.GetPads() if p.GetNetname() == name
        }
        if not pads:
            raise ValueError(f"Net {name} has no pads")

        def point(item) -> Point:
            """Position of a pad or via as a Point, in nm."""
            p = item.GetPosition()
            return Point(int(p.x), int(p.y))

        routing = {layer: layer_ids[layer] for layer in layers}
        places = {uid: pad_places(pad, routing) for uid, pad in pads.items()}
        pad_sites = frozenset(itertools.chain.from_iterable(places.values()))
        positions = frozenset(
            site
            for uid, sites in places.items()
            for site in sites
            if site.point == point(pads[uid])
        )
        pours = PourPieces(board, name)
        if lone_pads is None:
            lone_pads = include_zone_access
        connectivity = board.GetConnectivity()
        copper = dict(pads)
        copper.update(
            (item.m_Uuid.AsString(), item)
            for item in board.GetTracks()
            if item.GetNetname() == name
        )
        pending = set(copper)
        islands = []
        while pending:
            budget.check()
            uid = min(pending)
            linked = {
                p.m_Uuid.AsString(): p
                for p in connectivity.GetConnectedItems(copper[uid])
                if p.GetNetname() == name
            }
            linked[uid] = copper[uid]
            members = tuple(sorted(set(linked) & pads.keys()))
            pending.difference_update(set(linked) & copper.keys())
            # KiCad counts no spokes to a piece of a pour that touches only this pad
            # once a track with a bend above it leaves the pad. A track on its layer
            # joins the piece.
            alone = (
                pours.alone(pads[members[0]], zone_via_margin)
                if lone_pads and len(members) == 1
                else set()
            )
            joining = {layer for layer in layers if layer_ids[layer] in alone}
            sites: set[Site] = set()
            segments = []
            for identifier, item in linked.items():
                active = [layer for layer in layers if item.IsOnLayer(layer_ids[layer])]
                if identifier in places:
                    sites.update(
                        site
                        for site in places[identifier]
                        if not joining or site.layer in joining
                    )
                elif isinstance(item, pcbnew.PCB_VIA):
                    sites.update(Site(point(item), layer) for layer in active)
                elif isinstance(item, pcbnew.PCB_TRACK):
                    a, b = item.GetStart(), item.GetEnd()
                    segment = Segment(
                        Point(int(a.x), int(a.y)),
                        Point(int(b.x), int(b.y)),
                        board.GetStandardLayerName(item.GetLayer()),
                    )
                    sites.update(
                        Site(p, layer)
                        for layer in active
                        for p in (segment.start, segment.end)
                    )
                    # A branch would divide the track, which a lock or a group forbids.
                    fixed = item.IsLocked() or item.GetParentGroup() is not None
                    if active and not (fixed or isinstance(item, pcbnew.PCB_ARC)):
                        dx, dy = b.x - a.x, b.y - a.y
                        if (dx or dy) and (not dx or not dy or abs(dx) == abs(dy)):
                            segments.append(segment)
            if segments:
                sites.update(
                    branch_sites(
                        tuple(segments),
                        tuple(pad_sites),
                        budget.limits.sites_per_island,
                    )
                )
            ordered = sorted(
                sites, key=lambda s: (s not in positions, s in pad_sites, s.key)
            )
            budget.pruned += max(0, len(ordered) - budget.limits.sites_per_island)
            if not ordered:
                raise ValueError(
                    f"No access to an existing {name} island on the permitted layers"
                )
            islands.append(
                Island(uid, tuple(ordered[: budget.limits.sites_per_island]), members)
            )
        # Item identifiers are random, so a rebuilt board would route differently.
        islands.sort(key=lambda island: island.sites[0].key)
        tracks, vias, unsupported = [], [], False
        for item in board.GetTracks():
            if item.GetNetname() != name:
                continue
            if isinstance(item, pcbnew.PCB_VIA):
                sizes = tuple(
                    (layer, copper_width(item, layer=identifier))
                    for layer, identifier in layer_ids.items()
                    if item.IsOnLayer(identifier)
                )
                vias.append(
                    ExistingVia(
                        point(item),
                        name,
                        sizes,
                        int(item.GetDrillValue()),
                        item.GetViaType() == pcbnew.VIATYPE_THROUGH,
                    )
                )
            elif isinstance(item, pcbnew.PCB_ARC):
                unsupported = True
            else:
                a, b = item.GetStart(), item.GetEnd()
                tracks.append(
                    (
                        Segment(
                            Point(int(a.x), int(a.y)),
                            Point(int(b.x), int(b.y)),
                            board.GetStandardLayerName(item.GetLayer()),
                        ),
                        copper_width(item),
                    )
                )
        if include_zone_access:
            islands = list(
                zone_access_sites(
                    board, name, layers, islands, positions, budget, zone_via_margin
                )
            )
        copper = PadCopper(
            tuple(shape for pad in pads.values() for shape in pad_shapes(pad, routing))
        )
        net = Net(name, tuple(islands), tuple(s for s, _ in tracks), pad_sites, copper)
        return NativeNet(net, tuple(tracks), tuple(vias), unsupported)


discover = NativeNetDiscovery()


class NetContracts:
    """Builds the connection contracts a validated route must keep."""

    def __call__(self, board, names: tuple[str, ...]) -> list[RouteContract]:
        """Bind every pad UUID via its original copper anchor, even for moved pads."""
        result = []
        for name in names:
            pads = sorted(
                (p for p in board.GetPads() if p.GetNetname() == name),
                key=lambda p: p.m_Uuid.AsString(),
            )
            if not pads:
                raise ValueError(f"Net {name} has no pads")
            sites = []
            for pad in pads:
                layer = next(
                    layer
                    for layer in (
                        board.GetStandardLayerName(identifier)
                        for identifier in board.GetEnabledLayers().CuStack()
                    )
                    if pad.IsOnLayer(board.GetLayerID(layer))
                )
                at = pad.GetPosition()
                sites.append(Site(Point(int(at.x), int(at.y)), layer))
            first = sites[0]
            if len(sites) == 1:
                # A single pad can still have detached tracks or vias on its net.
                # The self-anchor binds the net; full-net validation checks every
                # remaining copper island rather than treating this as completion.
                result.append(
                    RouteContract(
                        name, first.point, first.layer, first.point, first.layer
                    )
                )
                continue
            result.extend(
                RouteContract(name, first.point, first.layer, s.point, s.layer)
                for s in sites[1:]
            )
        return result


contracts = NetContracts()


class JoinedContracts:
    """Builds the contracts of a plan that leaves parts of its net apart."""

    def __call__(self, net: Net, parts: tuple[Set[int], ...]) -> list[RouteContract]:
        """Tie one saved access site of each island to that of the first in its part.

        An island on its own needs no contract and may have no access site.
        """
        result = []
        for part in (part for part in parts if len(part) > 1):
            first, *others = (
                dict(island.zone_anchors).get(island.sites[0], island.sites[0])
                for island in (net.islands[index] for index in sorted(part))
            )
            result.extend(
                RouteContract(
                    net.name, first.point, first.layer, site.point, site.layer
                )
                for site in others
            )
        return result


joined_contracts = JoinedContracts()


class PlacementTrials:
    """Enumerates explicit part poses within the movement scope."""

    def __call__(
        self,
        snapshot: Snapshot,
        raw: object,
        names: set[str],
        budget: Budget,
        scope: MoveScope = MoveScope(),
    ):
        """Yield finite explicit poses the scope allows; never invent permission to move."""
        if not isinstance(raw, list):
            raise ValueError("movable must be an array of explicit pose choices")
        if not raw:
            yield {}, ()
            return
        board = load_board(snapshot.board_path)
        refs, choices = [], []
        for item in raw:
            if not isinstance(item, dict) or set(item) - {
                "reference",
                "positions_mm",
                "rotations_deg",
            }:
                raise ValueError("Unknown placement field")
            reference = item.get("reference")
            if not isinstance(reference, str) or not reference or reference in refs:
                raise ValueError("Movable references must be nonempty and distinct")
            scope.check(snapshot.original.decode("utf-8-sig"), (reference,))
            footprint = board.FindFootprintByReference(reference)
            affected = {
                p.GetNetname()
                for p in footprint.Pads()
                if p.GetNetname() and not p.GetNetname().startswith("unconnected-")
            }
            if not affected <= names:
                raise ValueError(
                    f"Include every net on movable {reference}: {sorted(affected - names)}"
                )
            positions = item.get("positions_mm")
            rotations = item.get(
                "rotations_deg", [float(footprint.GetOrientationDegrees())]
            )
            if (
                not isinstance(positions, list)
                or not positions
                or not isinstance(rotations, list)
                or not rotations
            ):
                raise ValueError(
                    "Provide nonempty positions_mm and optional rotations_deg arrays"
                )
            for position in positions:
                Point.from_mm(position)
            if any(
                isinstance(a, bool)
                or not isinstance(a, (int, float))
                or not math.isfinite(a)
                for a in rotations
            ):
                raise ValueError("Rotations must be finite numbers")
            refs.append(reference)
            choices.append(
                tuple((p[0], p[1], angle) for p in positions for angle in rotations)
            )
        if math.prod(len(c) for c in choices) > budget.limits.placement_trials:
            raise ValueError("Explicit placement combinations exceed placement_trials")
        # Every replacement is derived independently from the pristine snapshot.
        pristine = snapshot.directory / "poses"
        pristine.mkdir()
        base = native_path(pristine, ".kicad_pcb")
        base.write_bytes(snapshot.original)
        for values in itertools.product(*choices):
            budget.check()
            snapshot.board_path.write_bytes(snapshot.original)
            changes = [
                native_pose_change(base, ref, *pose, scope)
                for ref, pose in strict_zip(refs, values)
            ]
            if changes:
                snapshot.board_path.write_bytes(
                    CampaignPlanner(snapshot.directory).plan("pcb", changes).after
                )
            yield dict(strict_zip(refs, values)), tuple(changes)


placements = PlacementTrials()


class NativeObstacles:
    """Reads the obstacle model of a saved board file."""

    def __call__(self, path: Path, first_net: str, assume_refill: bool):
        """Read the obstacles of a board file.

        Inputs:
            path: .kicad_pcb file.
            first_net: the net to route.
            assume_refill: credit zones as refilled.
        Outputs:
            The obstacle snapshot of read_native_obstacles.
        """
        return read_native_obstacles(path, first_net, assume_refill=assume_refill)


obstacles = NativeObstacles()

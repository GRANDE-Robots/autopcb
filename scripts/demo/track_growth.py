"""track_growth.py: draw the new tracks of a board as if they were laid one by one.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from collections import defaultdict
from heapq import heappop, heappush
import json
from math import hypot

from PySide6.QtCore import QLineF
from PySide6.QtWidgets import QGraphicsLineItem

from autopcb.board_view import BoardView


class TrackGrowth:
    """Shows how one recorded board turns into the next one.

    The tracks of a net grow from one end of the net outwards. The nets start one after
    another, and each open connection that the new board makes disappears on the way.
    """

    # A net takes this part of the whole time, so several nets grow at once.
    NET_TIME = 0.3

    def __init__(self, view: BoardView, before: dict, after: dict):
        """Draw what both boards have and prepare the rest.

        Inputs:
            view: View to draw in.
            before: Geometry of the earlier board, with its open connections.
            after: Geometry of the later board, with its open connections.
        """
        old = {self._key(track) for track in before["tracks"]}
        kept, new = [], defaultdict(list)
        for track in after["tracks"]:
            if self._key(track) in old:
                kept.append(track)
            else:
                new[track["net"]].append(track)
        view.show_board({**after, "tracks": kept, "open": []})
        self.growing, self.closing = [], []
        for place, tracks in enumerate(new.values()):
            start = (1 - self.NET_TIME) * place / max(1, len(new) - 1)
            for track, begins, ends in self.schedule(tracks):
                self.growing.append(
                    (
                        view.add_track(track),
                        start + self.NET_TIME * begins,
                        start + self.NET_TIME * ends,
                    )
                )
        still = {self._key(connection) for connection in after["open"]}
        for connection in after["open"]:
            view.add_open(connection, width=2, ends=False)
        gone = [item for item in before["open"] if self._key(item) not in still]
        for place, connection in enumerate(gone, 1):
            items = view.add_open(connection, width=2, ends=False)
            self.closing.append((items, place / len(gone)))

    @staticmethod
    def _key(item: dict) -> str:
        """A text that is equal for equal geometry."""
        return json.dumps(item, sort_keys=True)

    @staticmethod
    def schedule(tracks: list[dict]) -> list[tuple[dict, float, float]]:
        """When each track of a net grows, from 0 to 1.

        Inputs:
            tracks: Tracks and vias of one net.
        Outputs:
            Each track with the times at which it begins and ends, in proportion to the
            way along the tracks from one end of the net. A track is turned so that it
            starts at the end that is reached first.
        """
        ways = defaultdict(list)
        for track in tracks:
            start, end = map(tuple, (track["start"], track["end"]))
            length = hypot(end[0] - start[0], end[1] - start[1])
            ways[start].append((end, length))
            ways[end].append((start, length))
        reached = {}
        for seed in sorted(ways, key=lambda place: (len(ways[place]), place)):
            queue = [(0.0, seed)] if seed not in reached else []
            while queue:
                way, place = heappop(queue)
                if way >= reached.get(place, float("inf")):
                    continue
                reached[place] = way
                for other, length in ways[place]:
                    heappush(queue, (way + length, other))
        longest = max(reached.values()) or 1.0
        planned = []
        for track in tracks:
            start, end = map(tuple, (track["start"], track["end"]))
            if reached[end] < reached[start]:
                start, end = end, start
                track = {**track, "start": list(start), "end": list(end)}
            planned.append((track, reached[start] / longest, reached[end] / longest))
        return planned

    def show(self, progress: float) -> None:
        """Show the board at a time between 0, the earlier board, and 1, the later one."""
        for items, begins, ends in self.growing:
            whole = progress >= ends
            for item in items:
                item.setVisible(whole)
            line = items[0]
            if begins < progress < ends and isinstance(line, QGraphicsLineItem):
                part = (progress - begins) / (ends - begins)
                full = line.data(0) or line.line()
                line.setData(0, full)
                line.setLine(QLineF(full.p1(), full.pointAt(part)))
                line.setVisible(True)
            elif whole and line.data(0):
                line.setLine(line.data(0))
        for items, ends in self.closing:
            for item in items:
                item.setVisible(progress < ends)

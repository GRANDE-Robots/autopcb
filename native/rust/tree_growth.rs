//! tree_growth.rs: plan the connections that join the islands of one net on a grid.
//!
//! Copyright: GRANDE Robots and Aaron John Sabu

use std::cmp::{Ordering, Reverse};
use std::collections::{BinaryHeap, HashSet};
use std::f64::consts::SQRT_2;

use crate::clock::PlanningClock;
use crate::congestion::{Claims, Prices};
use crate::grid::Grid;
use crate::problem::PlanningNet;

/// What a diagonal step costs beyond a straight one of the same number of columns.
const DIAGONAL: f64 = SQRT_2 - 1.0;

/// One planned connection of a net.
pub struct Connection {
    /// Index of the island that this connection joins to the tree.
    pub island: usize,
    /// Path from the tree built so far to the island.
    pub states: Vec<u32>,
}

/// The connections of a net in the order they were made.
pub type Tree = Vec<Connection>;

/// A step between neighbouring states of a layer.
#[derive(Clone, Copy)]
struct Step {
    dx: isize,
    dy: isize,
    /// Length in cells.
    length: f64,
}

/// A state that waits in the queue of a search.
#[derive(PartialEq)]
struct Entry {
    /// Estimated cost of the whole way over the state.
    whole: f64,
    /// Cost up to the state.
    value: f64,
    state: u32,
}

impl Eq for Entry {}

impl PartialOrd for Entry {
    /// Compare as `cmp` does.
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}

impl Ord for Entry {
    /// Compare the estimate, then the cost, then the state.
    fn cmp(&self, other: &Self) -> Ordering {
        self.whole
            .total_cmp(&other.whole)
            .then_with(|| self.value.total_cmp(&other.value))
            .then_with(|| self.state.cmp(&other.state))
    }
}

/// The estimated cost of the way from a cell to the nearest waiting island.
struct Approach {
    /// First and last column, first and last row of each island.
    boxes: Vec<[usize; 4]>,
    travel: f64,
    columns: usize,
    /// Whether every estimate is 0.
    idle: bool,
}

impl Approach {
    /// Islands left above which the nearest is close by and needs no estimate.
    const FEW: usize = 12;

    /// Draw the boxes around the islands that wait.
    fn new(grid: &Grid, net: &PlanningNet, waiting: &[usize]) -> Self {
        let frame = |&island: &usize| {
            let cells = net.islands[island]
                .iter()
                .map(|&state| state as usize % grid.area());
            cells.fold(None, |frame, cell| {
                let (x, y) = (cell % grid.columns, cell / grid.columns);
                let [left, right, top, bottom] = frame.unwrap_or([x, x, y, y]);
                Some([left.min(x), right.max(x), top.min(y), bottom.max(y)])
            })
        };
        Self {
            boxes: waiting.iter().filter_map(frame).collect(),
            travel: net.layer_cost.iter().copied().fold(f64::INFINITY, f64::min),
            columns: grid.columns,
            idle: waiting.len() > Self::FEW,
        }
    }

    /// The estimate at a cell.
    fn at(&self, cell: usize) -> f64 {
        if self.idle {
            return 0.0;
        }
        let (x, y) = (cell % self.columns, cell / self.columns);
        let mut nearest = f64::INFINITY;
        for &[left, right, top, bottom] in &self.boxes {
            let across = left.saturating_sub(x).max(x.saturating_sub(right));
            let down = top.saturating_sub(y).max(y.saturating_sub(bottom));
            let (long, short) = (across.max(down), across.min(down));
            nearest = nearest.min(long as f64 + DIAGONAL * short as f64);
        }
        nearest * self.travel
    }
}

/// Joins the islands of a net one by one, each time by the cheapest connection.
///
/// One search by the A* method serves the whole tree: the copper of each connection
/// becomes another place to start from, and the costs found so far stay.
pub struct TreeGrowth<'a> {
    grid: &'a Grid,
    leave_out: bool,
}

impl<'a> TreeGrowth<'a> {
    /// Most places of a pocket that is looked at before the search.
    const POCKET: usize = 1024;

    /// Create a search for one grid.
    ///
    /// Inputs:
    ///     grid: size of the grid.
    ///     leave_out: whether islands may be left open.
    pub fn new(grid: &'a Grid, leave_out: bool) -> Self {
        Self { grid, leave_out }
    }

    /// Plan the tree of a net.
    ///
    /// Inputs:
    ///     claims: surroundings of the other nets' copper.
    ///     prices: what contested places cost now.
    ///     clock: tells whether the time for planning is used up.
    ///     given_up: whether to leave each island open. Those without a path join them.
    /// Outputs:
    ///     The connections, or None when there are none, an island may not be left open
    ///     or the time is up.
    pub fn grow(
        &self,
        net: &PlanningNet,
        claims: &Claims,
        prices: &Prices,
        clock: &mut PlanningClock,
        given_up: &mut [bool],
    ) -> Option<Tree> {
        let mut waiting: Vec<usize> = (0..net.islands.len()).filter(|&i| !given_up[i]).collect();
        while !waiting.is_empty() {
            let root = waiting.remove(0);
            let tree = self.join(net, root, &mut waiting, claims, prices, clock);
            if waiting.is_empty() {
                return (!tree.is_empty()).then_some(tree);
            }
            if !self.leave_out || clock.is_up() {
                return None;
            }
            if !tree.is_empty() {
                for island in waiting {
                    given_up[island] = true;
                }
                return Some(tree);
            }
            given_up[root] = true;
        }
        None
    }

    /// Join islands to one of them until no other can be reached or time is up.
    ///
    /// Inputs:
    ///     root: the island to start from.
    ///     waiting: the others, rising. Those that are joined go.
    fn join(
        &self,
        net: &PlanningNet,
        root: usize,
        waiting: &mut Vec<usize>,
        claims: &Claims,
        prices: &Prices,
        clock: &mut PlanningClock,
    ) -> Tree {
        let (grid, area) = (self.grid, self.grid.area());
        // Tracks may enter blocked places of the net's own islands, vias may not.
        let mut shut = net.blocked.clone();
        for &state in net.islands.iter().flatten() {
            shut[state as usize] = false;
        }
        let mut closed = shut.clone();
        let mut cost = vec![f64::INFINITY; shut.len()];
        let mut parent = vec![None; shut.len()];
        let mut queue = BinaryHeap::new();
        let mut tree = Tree::new();
        let mut settled = 0;
        let mut begin = net.islands[root].clone();
        let mut ahead = Approach::new(grid, net, waiting);
        while !waiting.is_empty() {
            for state in begin.drain(..) {
                if cost[state as usize] != 0.0 {
                    (cost[state as usize], parent[state as usize]) = (0.0, None);
                    let whole = ahead.at(state as usize % area);
                    queue.push(Reverse(Entry {
                        whole,
                        value: 0.0,
                        state,
                    }));
                }
            }
            let Some(Reverse(Entry {
                whole,
                value,
                state,
            })) = queue.pop()
            else {
                break;
            };
            let place = state as usize;
            if closed[place] || value > cost[place] {
                continue;
            }
            let (layer, cell) = (place / area, place % area);
            let now = value + ahead.at(cell);
            if whole < now {
                // The island that this estimate was made for is joined.
                queue.push(Reverse(Entry {
                    whole: now,
                    value,
                    state,
                }));
                continue;
            }
            let reached = |&island: &usize| net.islands[island].binary_search(&state).is_ok();
            if waiting.iter().any(reached) {
                let mut path = self.path_back(state, &cost, &parent);
                begin.extend(&path);
                // Its neighbours have yet to be looked at from here.
                cost[place] = f64::INFINITY;
                for island in waiting.extract_if(.., |island| reached(island)) {
                    begin.extend(&net.islands[island]);
                    let states = std::mem::replace(&mut path, vec![state]);
                    tree.push(Connection { island, states });
                }
                ahead = Approach::new(grid, net, waiting);
                closed.copy_from_slice(&shut);
                continue;
            }
            if settled % 1024 == 0 && clock.is_up() {
                break;
            }
            settled += 1;
            closed[place] = true;
            let mut take = |following: usize, updated: f64| {
                if updated < cost[following] {
                    (cost[following], parent[following]) = (updated, Some(state));
                    let whole = updated + ahead.at(following % area);
                    let state = following as u32;
                    queue.push(Reverse(Entry {
                        whole,
                        value: updated,
                        state,
                    }));
                }
            };
            for (dx, dy) in [
                (1, 0),
                (1, 1),
                (0, 1),
                (-1, 1),
                (-1, 0),
                (-1, -1),
                (0, -1),
                (1, -1),
            ] {
                let Some(near) = grid.around(cell, &[(dx, dy)]).next() else {
                    continue;
                };
                let following = place - cell + near;
                if closed[following] {
                    continue;
                }
                let length = if dx != 0 && dy != 0 { SQRT_2 } else { 1.0 };
                let updated = value
                    + length
                        * net.layer_cost[layer]
                        * (1.0 + prices.tracks[following])
                        * (1.0 + prices.present * f64::from(claims.tracks[following]));
                take(following, updated);
            }
            if grid.layers == 1 || net.via_blocked[cell] {
                continue;
            }
            let updated = value
                + net.via_cost
                    * (1.0 + prices.vias[cell])
                    * (1.0 + prices.present * f64::from(claims.vias[cell]));
            for following in (cell..grid.states()).step_by(area) {
                if !net.blocked[following] {
                    take(following, updated);
                }
            }
        }
        tree
    }

    /// Follow a finished search back from a goal, going straight on where costs tie.
    ///
    /// Inputs:
    ///     state: the goal reached.
    ///     cost: cheapest cost of every state reached.
    ///     parent: the state before each one, none at a start.
    fn path_back(&self, mut state: u32, cost: &[f64], parent: &[Option<u32>]) -> Vec<u32> {
        let mut path = vec![state];
        let mut heading: Option<Step> = None;
        while let Some(mut before) = parent[state as usize] {
            let mut step = self.step(before, state);
            if let (Some(last), Some(next)) = (heading, step)
                && let Some(straight) = self.straight(state, last)
            {
                let spent = |from: u32, step: Step| {
                    (cost[state as usize] - cost[from as usize]) / step.length
                };
                // Every step into a state costs the same for each cell of travel.
                if Self::close(spent(straight, last), spent(before, next)) {
                    (before, step) = (straight, heading);
                }
            }
            (state, heading) = (before, step);
            path.push(state);
        }
        path.reverse();
        path
    }

    /// Whether two costs are equal but for rounding.
    fn close(one: f64, other: f64) -> bool {
        let limit = 1e-9 * one.abs().max(other.abs());
        one == other || limit.is_finite() && (one - other).abs() <= limit
    }

    /// The state from which a step leads to a state, if it is on the grid.
    fn straight(&self, state: u32, step: Step) -> Option<u32> {
        let cell = state as usize % self.grid.area();
        let before = self.grid.around(cell, &[(-step.dx, -step.dy)]).next()?;
        Some((state as usize - cell + before) as u32)
    }

    /// The step between two neighbouring states, or none for a via.
    fn step(&self, before: u32, state: u32) -> Option<Step> {
        let (columns, area) = (self.grid.columns, self.grid.area());
        let (before, state) = (before as usize, state as usize);
        let same = before / area == state / area;
        same.then(|| {
            let dx = (state % columns) as isize - (before % columns) as isize;
            let dy = (state % area / columns) as isize - (before % area / columns) as isize;
            let length = if dx != 0 && dy != 0 { SQRT_2 } else { 1.0 };
            Step { dx, dy, length }
        })
    }

    /// Find islands with no way to most of the others.
    ///
    /// A search from outside would visit the whole grid before it gave up.
    ///
    /// Outputs:
    ///     Whether each island is outside the largest group: one in a pocket, or the
    ///     group of those in none.
    pub fn walled_in(&self, net: &PlanningNet) -> Vec<bool> {
        let every = 0..net.islands.len();
        let mut groups: Vec<Vec<usize>> = vec![];
        for index in every.clone() {
            if groups.iter().flatten().any(|&island| island == index) {
                continue;
            }
            if let Some(pocket) = self.pocket(net, &net.islands[index]) {
                let inside = |&island: &usize| {
                    let mut states = net.islands[island].iter();
                    island == index || states.any(|state| pocket.contains(state))
                };
                groups.push(every.clone().filter(inside).collect());
            }
        }
        let free = every
            .clone()
            .filter(|island| !groups.iter().flatten().any(|i| i == island));
        let mut largest: Vec<usize> = free.collect();
        for group in groups {
            if group.len() > largest.len() {
                largest = group;
            }
        }
        every.map(|island| !largest.contains(&island)).collect()
    }

    /// The places that a net can reach from some of its own.
    ///
    /// Outputs:
    ///     The places, or None when there are more than `POCKET` others.
    fn pocket(&self, net: &PlanningNet, states: &[u32]) -> Option<HashSet<u32>> {
        let (grid, area) = (self.grid, self.grid.area());
        let own: HashSet<u32> = net.islands.iter().flatten().copied().collect();
        let mut reached: HashSet<u32> = states.iter().copied().collect();
        let mut front = states.to_vec();
        while let Some(state) = front.pop() {
            let cell = state as usize % area;
            let base = state as usize - cell;
            let beside = grid.around(
                cell,
                &[
                    (1, 0),
                    (1, 1),
                    (0, 1),
                    (-1, 1),
                    (-1, 0),
                    (-1, -1),
                    (0, -1),
                    (1, -1),
                ],
            );
            let mut beside: Vec<usize> = beside.map(|near| base + near).collect();
            if grid.layers > 1 && !net.via_blocked[cell] {
                beside.extend((cell..grid.states()).step_by(area));
            }
            for following in beside {
                let open = !net.blocked[following] || own.contains(&(following as u32));
                if open && reached.insert(following as u32) {
                    front.push(following as u32);
                }
            }
            if reached.len() > states.len() + Self::POCKET {
                return None;
            }
        }
        Some(reached)
    }
}

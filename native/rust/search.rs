//! search.rs: search the cheapest ways on the grid from the tree of a net.
//!
//! Copyright: GRANDE Robots and Aaron John Sabu

use std::f64::consts::SQRT_2;

use crate::approach::Approach;
use crate::congestion::Congestion;
use crate::grid::Grid;
use crate::mask::Mask;
use crate::problem::PlanningNet;
use crate::queue::{Entry, Queue};

/// A step to a neighbouring cell on the same layer.
struct Step {
    columns: i32,
    rows: i32,
    /// Change of the place.
    offset: isize,
}

/// A search by the A* method that goes on when its goal is reached.
pub struct Search<'a> {
    grid: &'a Grid,
    /// The steps to the nine places of a square in rising order. The middle one stays.
    steps: [Step; 9],
    /// Cost of the cheapest way found so far to each place.
    cost: Vec<f64>,
    /// How that way comes to the place: the index of a step, `VIA` and the layer that a
    /// via comes from, or `START`.
    origin: Vec<u8>,
    /// Places that have a cost, some more than once.
    reached: Vec<u32>,
    /// Places where a track may go and from which no steps were taken yet.
    open: Mask,
    /// Places of the islands to reach.
    goals: Mask,
    queue: Queue,
    /// Cost of the cheapest way to each cell from which vias were tried.
    drilled: Vec<f64>,
    /// Cells from which vias were tried.
    bores: Vec<u32>,
}

impl<'a> Search<'a> {
    /// Lengths in cells of the steps to the nine places of a square.
    const LENGTHS: [f64; 9] = [SQRT_2, 1.0, SQRT_2, 1.0, 0.0, 1.0, SQRT_2, 1.0, SQRT_2];
    const VIA: usize = 9;
    const START: u8 = u8::MAX;

    /// Create a search for one grid.
    pub fn new(grid: &'a Grid) -> Self {
        let steps = std::array::from_fn(|index| {
            let (columns, rows) = (index as i32 % 3 - 1, index as i32 / 3 - 1);
            let offset = rows as isize * grid.stride as isize + columns as isize;
            Step {
                columns,
                rows,
                offset,
            }
        });
        Self {
            grid,
            steps,
            cost: vec![f64::INFINITY; grid.places()],
            origin: vec![Self::START; grid.places()],
            reached: vec![],
            open: Mask::new(grid.places()),
            goals: Mask::new(grid.places()),
            queue: Queue::new(),
            drilled: vec![f64::INFINITY; grid.area],
            bores: vec![],
        }
    }

    /// Search for some islands of a net from now on, with every place open again.
    pub fn aim(&mut self, net: &PlanningNet, waiting: &[usize]) {
        // Tracks may enter blocked places of the net's own islands, vias may not.
        self.open.copy(&net.free);
        for &place in net.islands.iter().flatten() {
            self.open.insert(place);
        }
        // Islands that an earlier net had to leave open are goals until now.
        self.goals.clear();
        for &place in waiting.iter().flat_map(|&island| &net.islands[island]) {
            self.goals.insert(place);
        }
        self.queue.renew();
    }

    /// Search from some places, too.
    pub fn start(&mut self, places: &[u32], ahead: &Approach) {
        for &place in places {
            if self.cost[place as usize] != 0.0 {
                let (column, row) = self.grid.position(self.grid.split(place).1);
                self.reach(Self::START, Entry::new(ahead.at(column, row), 0.0, place));
            }
        }
    }

    /// Whether a place belongs to an island to reach.
    pub fn is_goal(&self, place: u32) -> bool {
        self.goals.contains(place)
    }

    /// Take the place that comes next out of the queue.
    ///
    /// Outputs:
    ///     The place and its cost.
    pub fn next(&mut self, ahead: &Approach) -> Option<(u32, f64)> {
        loop {
            let live = |entry: &Entry| entry.value <= self.cost[entry.place as usize];
            let (entry, renewed) = self.queue.pop(live)?;
            let Entry {
                whole,
                value,
                place,
                ..
            } = entry;
            if !live(&entry) || !self.open.contains(place) {
                continue;
            }
            if !renewed {
                let (column, row) = self.grid.position(self.grid.split(place).1);
                let now = value + ahead.at(column, row);
                if whole < now {
                    // The island that this estimate was made for is joined.
                    self.queue.push(Entry::new(now, value, place));
                    continue;
                }
            }
            return Some((place, value));
        }
    }

    /// Close a place and take the steps and vias from it.
    pub fn settle(
        &mut self,
        place: u32,
        value: f64,
        net: &PlanningNet,
        congestion: &Congestion,
        ahead: &Approach,
    ) {
        let grid = self.grid;
        self.open.remove(place);
        let (layer, cell) = grid.split(place);
        let (column, row) = grid.position(cell);
        let first = place as usize - grid.stride - 1;
        // Which steps make a cheaper way cannot be foreseen, so all are worked out before
        // the first branch.
        let travel = net.layer_cost[layer];
        let mut values = [0.0; 9];
        let mut cheaper = 0;
        for (row, values) in values.as_chunks_mut::<3>().0.iter_mut().enumerate() {
            let first = first + row * grid.stride;
            let lengths = [0, 1, 2].map(|column| Self::LENGTHS[3 * row + column] * travel);
            let costs = congestion.tracks.costs(first, lengths);
            let known: &[f64; 3] = self.cost[first..].first_chunk().expect("a frame");
            for column in 0..3 {
                values[column] = value + costs[column];
                cheaper |= u32::from(values[column] < known[column]) << (3 * row + column);
            }
        }
        cheaper &= self.open.square(first, grid.stride);
        while cheaper != 0 {
            let index = cheaper.trailing_zeros() as usize;
            cheaper &= cheaper - 1;
            let step = &self.steps[index];
            let whole = values[index] + ahead.at(column + step.columns, row + step.rows);
            let next = place.wrapping_add_signed(step.offset as i32);
            self.reach(index as u8, Entry::new(whole, values[index], next));
        }
        if value < self.drilled[cell as usize] && net.via_free.contains(cell) {
            self.drilled[cell as usize] = value;
            self.bores.push(cell);
            let [cost] = congestion.vias.costs(cell as usize, [net.via_cost]);
            let whole = value + cost + ahead.at(column, row);
            for next in (0..grid.layers).map(|layer| (layer * grid.area) as u32 + cell) {
                if value + cost < self.cost[next as usize] && net.free.contains(next) {
                    let origin = (Self::VIA + layer) as u8;
                    self.reach(origin, Entry::new(whole, value + cost, next));
                }
            }
        }
    }

    /// Note a cheaper way to a place and put the place into the queue.
    fn reach(&mut self, origin: u8, entry: Entry) {
        self.cost[entry.place as usize] = entry.value;
        self.origin[entry.place as usize] = origin;
        self.reached.push(entry.place);
        self.queue.push(entry);
    }

    /// The cheapest way to a place, going straight on where costs tie.
    ///
    /// The place loses its cost, as its neighbours have yet to be looked at from here.
    pub fn path_to(&mut self, goal: u32) -> Vec<u32> {
        let mut path = vec![goal];
        let mut place = goal as usize;
        let mut last: Option<usize> = None;
        while self.origin[place] != Self::START {
            let mut index = self.origin[place] as usize;
            let mut before = if index < Self::VIA {
                place.wrapping_add_signed(-self.steps[index].offset)
            } else {
                (index - Self::VIA) * self.grid.area + place % self.grid.area
            };
            if let Some(last) = last.filter(|_| index < Self::VIA) {
                let straight = place.wrapping_add_signed(-self.steps[last].offset);
                let spent = |from: usize, index: usize| {
                    (self.cost[place] - self.cost[from]) / Self::LENGTHS[index]
                };
                // Every step into a place costs the same for each cell of travel.
                if Self::close(spent(straight, last), spent(before, index)) {
                    (before, index) = (straight, last);
                }
            }
            place = before;
            last = Some(index).filter(|&index| index < Self::VIA);
            path.push(place as u32);
        }
        self.cost[goal as usize] = f64::INFINITY;
        path.reverse();
        path
    }

    /// Whether two costs are equal but for rounding.
    fn close(one: f64, other: f64) -> bool {
        let limit = 1e-9 * one.abs().max(other.abs());
        one == other || limit.is_finite() && (one - other).abs() <= limit
    }

    /// Forget all ways.
    pub fn clear(&mut self) {
        for place in self.reached.drain(..) {
            self.cost[place as usize] = f64::INFINITY;
        }
        for cell in self.bores.drain(..) {
            self.drilled[cell as usize] = f64::INFINITY;
        }
        self.queue.clear();
    }
}

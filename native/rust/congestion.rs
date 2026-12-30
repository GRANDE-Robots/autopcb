//! congestion.rs: what the places of a planning grid cost while nets contest them.
//!
//! Copyright: GRANDE Robots and Aaron John Sabu

use crate::grid::Grid;

/// Track centre states and via centre cells of a net, each once.
#[derive(Default)]
pub struct Copper {
    pub tracks: Vec<u32>,
    pub vias: Vec<u32>,
}

impl Copper {
    /// Drop what is in the lists more than once.
    pub fn unique(mut self) -> Self {
        for places in [&mut self.tracks, &mut self.vias] {
            places.sort_unstable();
            places.dedup();
        }
        self
    }
}

/// Places of a net that others claim, with the number of other nets.
#[derive(Default)]
pub struct Contested {
    pub tracks: Vec<(u32, u32)>,
    pub vias: Vec<(u32, u32)>,
}

impl Contested {
    /// How many places are contested.
    pub fn len(&self) -> usize {
        self.tracks.len() + self.vias.len()
    }
}

/// The places that the nets' planned copper keeps other nets out of.
pub struct Claims<'a> {
    grid: &'a Grid,
    /// Nets that claim each state for tracks.
    pub tracks: Vec<u32>,
    /// Nets that claim each cell for vias.
    pub vias: Vec<u32>,
    track_disc: Vec<(isize, isize)>,
    mixed_disc: Vec<(isize, isize)>,
    via_disc: Vec<(isize, isize)>,
    halos: Vec<Copper>,
}

impl<'a> Claims<'a> {
    /// Start with no claims.
    ///
    /// Inputs:
    ///     grid: size and spacing of the grid.
    ///     nets: number of nets.
    pub fn new(grid: &'a Grid, nets: usize) -> Self {
        Self {
            grid,
            tracks: vec![0; grid.states()],
            vias: vec![0; grid.area()],
            track_disc: Grid::disc(grid.track_reach),
            mixed_disc: Grid::disc(grid.via_track_reach),
            via_disc: Grid::disc(grid.via_reach),
            halos: (0..nets).map(|_| Copper::default()).collect(),
        }
    }

    /// Drop a net's claims, if it has any.
    pub fn release(&mut self, net: usize) {
        let halo = std::mem::take(&mut self.halos[net]);
        for state in halo.tracks {
            self.tracks[state as usize] -= 1;
        }
        for cell in halo.vias {
            self.vias[cell as usize] -= 1;
        }
    }

    /// Claim the surroundings of a net's planned copper. A via claims every layer.
    pub fn claim(&mut self, net: usize, copper: &Copper) {
        let (grid, area) = (self.grid, self.grid.area());
        let mut halo = Copper::default();
        for &state in &copper.tracks {
            let cell = state as usize % area;
            let base = state as usize - cell;
            let near = grid.around(cell, &self.track_disc);
            halo.tracks.extend(near.map(|near| (base + near) as u32));
            let near = grid.around(cell, &self.mixed_disc);
            halo.vias.extend(near.map(|near| near as u32));
        }
        for &cell in &copper.vias {
            let near = grid.around(cell as usize, &self.via_disc);
            halo.vias.extend(near.map(|near| near as u32));
            for near in grid.around(cell as usize, &self.mixed_disc) {
                let above = (near..grid.states()).step_by(area);
                halo.tracks.extend(above.map(|state| state as u32));
            }
        }
        let halo = halo.unique();
        for &state in &halo.tracks {
            self.tracks[state as usize] += 1;
        }
        for &cell in &halo.vias {
            self.vias[cell as usize] += 1;
        }
        self.halos[net] = halo;
    }

    /// Find the copper of a net with claims that is too close to other nets'.
    ///
    /// The net claims all places of its own copper itself.
    pub fn others(&self, copper: &Copper) -> Contested {
        let count = |claims: &[u32], places: &[u32]| {
            let counts = places
                .iter()
                .map(|&place| (place, claims[place as usize] - 1));
            counts.filter(|&(_, count)| count > 0).collect()
        };
        Contested {
            tracks: count(&self.tracks, &copper.tracks),
            vias: count(&self.vias, &copper.vias),
        }
    }
}

/// What the places on a grid cost while nets contest them.
pub struct Prices {
    /// Price now of a place that another net claims.
    pub present: f64,
    /// What each state and each cell for vias costs more since it was contested.
    pub tracks: Vec<f64>,
    pub vias: Vec<f64>,
    /// Contested places of each net, added up over the rounds.
    pub pressure: Vec<usize>,
    lowest: usize,
    stale: usize,
}

impl Prices {
    /// Rounds without a new low in contested places after which nets do not all fit.
    const PATIENCE: usize = 8;
    const GROWTH: f64 = 1.6;
    const HISTORY_STEP: f64 = 0.5;

    /// Start with places that nets have never contested.
    ///
    /// Inputs:
    ///     grid: size of the grid.
    ///     nets: number of nets.
    ///     present: price now of a place another net claims.
    pub fn new(grid: &Grid, nets: usize, present: f64) -> Self {
        Self {
            present,
            tracks: vec![0.0; grid.states()],
            vias: vec![0.0; grid.area()],
            pressure: vec![0; nets],
            lowest: usize::MAX,
            stale: 0,
        }
    }

    /// Make contested places dearer for every later round.
    ///
    /// Outputs:
    ///     How many places are contested.
    pub fn rise(&mut self, contested: &[(usize, Contested)]) -> usize {
        let mut total = 0;
        for (net, places) in contested {
            for &(state, count) in &places.tracks {
                self.tracks[state as usize] += Self::HISTORY_STEP * f64::from(count);
            }
            for &(cell, count) in &places.vias {
                self.vias[cell as usize] += Self::HISTORY_STEP * f64::from(count);
            }
            self.pressure[*net] += places.len();
            total += places.len();
        }
        self.stale = if total < self.lowest {
            0
        } else {
            self.stale + 1
        };
        self.lowest = self.lowest.min(total);
        self.present = if self.present == 0.0 {
            1.0
        } else {
            self.present * Self::GROWTH
        };
        total
    }

    /// Whether more rounds have stopped helping.
    pub fn settled(&self) -> bool {
        self.stale >= Self::PATIENCE
    }
}

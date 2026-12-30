//! congestion.rs: what the places of a planning grid cost while nets contest them.
//!
//! Copyright: GRANDE Robots and Aaron John Sabu

use crate::grid::Grid;
use crate::tree_growth::Tree;

/// Places on the tracks and at the vias of nets.
#[derive(Clone, Default)]
struct Places {
    tracks: Vec<u32>,
    vias: Vec<u32>,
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

    /// Whether a place is in one of the two lists, which are rising.
    pub fn has(places: &[(u32, u32)], place: u32) -> bool {
        places
            .binary_search_by_key(&place, |&(place, _)| place)
            .is_ok()
    }
}

/// What a place costs beyond free ground.
#[derive(Clone, Copy)]
struct Place {
    /// 1 and what was added each time that nets contested the place.
    history: f32,
    /// Nets that claim the place now.
    claims: u32,
}

impl Place {
    /// A place that no net claims or contested.
    const FREE: Self = Self {
        history: 1.0,
        claims: 0,
    };
}

/// The claims of the nets on places of one kind, and what the places cost.
pub struct Ground {
    places: Vec<Place>,
    /// The claim that came to each place last.
    last: Vec<u32>,
    /// By what factor a number of claims makes a place dearer now.
    crowd: Vec<f64>,
}

impl Ground {
    /// Start with places that no net claims.
    fn new(places: usize, nets: usize) -> Self {
        Self {
            places: vec![Place::FREE; places],
            last: vec![0; places],
            crowd: vec![1.0; nets + 1],
        }
    }

    /// What it costs to enter some places in a row.
    ///
    /// Inputs:
    ///     first: the first of them.
    ///     free: the cost of each on ground that no net contested or claims.
    pub fn costs<const N: usize>(&self, first: usize, free: [f64; N]) -> [f64; N] {
        let places: &[Place; N] = self.places[first..].first_chunk().expect("a frame");
        std::array::from_fn(|index| {
            let Place { history, claims } = places[index];
            free[index] * f64::from(history) * self.crowd[claims as usize]
        })
    }

    /// Add a claim to the places around one, unless it is there already.
    ///
    /// Inputs:
    ///     claim: number of the claim.
    ///     halo: gets the places that the claim is new to.
    fn claim(&mut self, place: usize, disc: &[isize], claim: u32, halo: &mut Vec<u32>) {
        for &offset in disc {
            let near = place.wrapping_add_signed(offset);
            if self.last[near] != claim {
                self.last[near] = claim;
                self.places[near].claims += 1;
                halo.push(near as u32);
            }
        }
    }

    /// Take a claim away from its places.
    fn release(&mut self, halo: &mut Vec<u32>) {
        for place in halo.drain(..) {
            self.places[place as usize].claims -= 1;
        }
    }

    /// The places among some of a net's own that other nets claim too.
    fn others(&self, own: &[u32]) -> Vec<(u32, u32)> {
        let counts = own
            .iter()
            .map(|&place| (place, self.places[place as usize].claims - 1));
        counts.filter(|&(_, count)| count > 0).collect()
    }

    /// Set the price of a place that another net claims.
    fn charge(&mut self, present: f64) {
        for (claims, crowd) in self.crowd.iter_mut().enumerate() {
            *crowd = 1.0 + present * claims as f64;
        }
    }

    /// Make contested places dearer for good.
    fn remember(&mut self, contested: &[(u32, u32)]) {
        for &(place, count) in contested {
            // Halves are exact in this format up to 8 million.
            self.places[place as usize].history += Congestion::HISTORY_STEP * count as f32;
        }
    }

    /// Forget that places were contested.
    fn forget(&mut self) {
        for place in &mut self.places {
            place.history = 1.0;
        }
    }
}

/// The planned copper of the nets, the places it keeps other nets out of and their price.
pub struct Congestion<'a> {
    grid: &'a Grid,
    /// The states for tracks.
    pub tracks: Ground,
    /// The cells for vias.
    pub vias: Ground,
    copper: Vec<Places>,
    halos: Vec<Places>,
    /// Number of claims that were ever made.
    made: u32,
    /// Price now of a place that another net claims.
    present: f64,
    /// Contested places of each net, added up over the rounds.
    pub pressure: Vec<usize>,
    lowest: usize,
    stale: usize,
}

impl<'a> Congestion<'a> {
    /// Rounds without a new low in contested places after which nets do not all fit.
    const PATIENCE: usize = 8;
    const GROWTH: f64 = 1.6;
    const HISTORY_STEP: f32 = 0.5;

    /// Start with places that nets have never contested.
    pub fn new(grid: &'a Grid, nets: usize) -> Self {
        Self {
            grid,
            tracks: Ground::new(grid.places(), nets),
            vias: Ground::new(grid.area, nets),
            copper: vec![Places::default(); nets],
            halos: vec![Places::default(); nets],
            made: 0,
            present: 0.0,
            pressure: vec![0; nets],
            lowest: usize::MAX,
            stale: 0,
        }
    }

    /// Drop a net's claims, if it has any.
    pub fn release(&mut self, net: usize) {
        let halo = &mut self.halos[net];
        self.tracks.release(&mut halo.tracks);
        self.vias.release(&mut halo.vias);
    }

    /// Claim the surroundings of a net's tree. A via claims every layer.
    pub fn claim(&mut self, net: usize, tree: &Tree) {
        let grid = self.grid;
        let (copper, halo) = (&mut self.copper[net], &mut self.halos[net]);
        *copper = Places {
            tracks: tree.iter().flat_map(|link| &link.places).copied().collect(),
            vias: tree.iter().flat_map(|link| link.vias(grid)).collect(),
        };
        for places in [&mut copper.tracks, &mut copper.vias] {
            places.sort_unstable();
            places.dedup();
        }
        self.made += 1;
        let made = self.made;
        for &place in &copper.tracks {
            let (place, cell) = (place as usize, place as usize % grid.area);
            self.tracks
                .claim(place, &grid.track_disc, made, &mut halo.tracks);
            self.vias
                .claim(cell, &grid.mixed_disc, made, &mut halo.vias);
        }
        for &cell in &copper.vias {
            let cell = cell as usize;
            self.vias.claim(cell, &grid.via_disc, made, &mut halo.vias);
            for place in (cell..grid.places()).step_by(grid.area) {
                self.tracks
                    .claim(place, &grid.mixed_disc, made, &mut halo.tracks);
            }
        }
    }

    /// Find the copper of a net with claims that is too close to other nets'.
    ///
    /// The net claims all places of its own copper itself.
    pub fn others(&self, net: usize) -> Contested {
        Contested {
            tracks: self.tracks.others(&self.copper[net].tracks),
            vias: self.vias.others(&self.copper[net].vias),
        }
    }

    /// Make contested places dearer for every later round.
    ///
    /// Outputs:
    ///     How many places are contested.
    pub fn rise(&mut self, contested: &[(usize, Contested)]) -> usize {
        let mut total = 0;
        for (net, places) in contested {
            self.tracks.remember(&places.tracks);
            self.vias.remember(&places.vias);
            self.pressure[*net] += places.len();
            total += places.len();
        }
        self.stale = if total < self.lowest {
            0
        } else {
            self.stale + 1
        };
        self.lowest = self.lowest.min(total);
        self.charge(if self.present == 0.0 {
            1.0
        } else {
            self.present * Self::GROWTH
        });
        total
    }

    /// Whether more rounds have stopped helping.
    pub fn settled(&self) -> bool {
        self.stale >= Self::PATIENCE
    }

    /// Forget what places cost and which nets contested them. The claims stay.
    pub fn forget(&mut self) {
        self.tracks.forget();
        self.vias.forget();
        self.pressure.fill(0);
        (self.lowest, self.stale) = (usize::MAX, 0);
        self.charge(1.0);
    }

    /// Set the price of a place that another net claims.
    fn charge(&mut self, present: f64) {
        self.present = present;
        self.tracks.charge(present);
        self.vias.charge(present);
    }
}

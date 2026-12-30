//! negotiation.rs: plan every net of a problem together by negotiated congestion.
//!
//! Nets may share cells at a price that rises each round, until no two nets are closer
//! than their copper allows. `native/README.md` has the rules that make the plan the
//! same as that of `scripts/pcb/net_routing/negotiation.py`.
//!
//! Copyright: GRANDE Robots and Aaron John Sabu

use std::collections::HashMap;
use std::f64::consts::SQRT_2;

use crate::answer::Answer;
use crate::clock::PlanningClock;
use crate::congestion::{Claims, Contested, Copper, Prices};
use crate::problem::Problem;
use crate::tree_growth::{Connection, Tree, TreeGrowth};

/// The contested nets with their places.
type Dispute = Vec<(usize, Contested)>;

/// Plans every net together: each round plans the nets again that are too close to
/// another at the current prices and raises the price of the places they contest.
pub struct NegotiatedPlan<'a> {
    problem: &'a Problem,
    clock: &'a mut PlanningClock,
    growth: TreeGrowth<'a>,
    claims: Claims<'a>,
    prices: Prices,
    /// The tree of each net and the nets that have one, in the order they got it.
    trees: Vec<Tree>,
    planned: Vec<usize>,
    /// Length of the first tree that each net had.
    first_length: Vec<Option<f64>>,
    /// Whether each island of each net is left open.
    given_up: Vec<Vec<bool>>,
    rounds: Vec<usize>,
}

impl<'a> NegotiatedPlan<'a> {
    /// Prepare to plan a problem until the clock ends it.
    pub fn new(problem: &'a Problem, clock: &'a mut PlanningClock) -> Self {
        let (grid, count) = (&problem.grid, problem.nets.len());
        let growth = TreeGrowth::new(grid, problem.leave_out);
        Self {
            problem,
            clock,
            claims: Claims::new(grid, count),
            prices: Prices::new(grid, count, 0.0),
            trees: (0..count).map(|_| Tree::new()).collect(),
            planned: vec![],
            first_length: vec![None; count],
            given_up: problem
                .nets
                .iter()
                .map(|net| growth.walled_in(net))
                .collect(),
            rounds: vec![],
            growth,
        }
    }

    /// Negotiate until no two nets are too close.
    pub fn negotiate(mut self) -> Answer {
        let leave_out = self.problem.leave_out;
        let walled = self
            .given_up
            .iter()
            .position(|islands| islands.contains(&true));
        if !leave_out && walled.is_some() {
            return self.failure(walled, vec![], false);
        }
        let mut waiting: Vec<usize> = (0..self.problem.nets.len()).collect();
        let mut late = false;
        while !waiting.is_empty() && !late {
            for net in waiting {
                match self.take_turn(net) {
                    Turn::Planned => (),
                    Turn::Late => {
                        late = true;
                        break;
                    }
                    Turn::Unreachable if leave_out => (),
                    Turn::Unreachable => return self.failure(Some(net), vec![], false),
                }
            }
            let mut dispute = self.dispute();
            self.rounds.push(self.prices.rise(&dispute));
            if !leave_out && (late || !dispute.is_empty() && self.prices.settled()) {
                return self.failure(None, dispute, late);
            }
            while !dispute.is_empty() && (late || self.prices.settled()) {
                self.cut(&dispute);
                dispute = self.dispute();
                if !late {
                    let nets = self.problem.nets.len();
                    self.prices = Prices::new(&self.problem.grid, nets, 1.0);
                }
            }
            waiting = dispute.into_iter().map(|(net, _)| net).collect();
            waiting.sort_unstable();
        }
        self.agreement(late)
    }

    /// Plan a net again at the current prices.
    fn take_turn(&mut self, net: usize) -> Turn {
        self.claims.release(net);
        let tree = self.growth.grow(
            &self.problem.nets[net],
            &self.claims,
            &self.prices,
            self.clock,
            &mut self.given_up[net],
        );
        let turn = match tree {
            Some(tree) => {
                let length = self.length(net, &tree);
                self.first_length[net].get_or_insert(length);
                if self.trees[net].is_empty() {
                    self.planned.push(net);
                }
                self.trees[net] = tree;
                Turn::Planned
            }
            None if self.clock.is_up() => Turn::Late,
            None => {
                self.drop_tree(net);
                Turn::Unreachable
            }
        };
        if !self.trees[net].is_empty() {
            let copper = self.copper(&self.trees[net]);
            self.claims.claim(net, &copper);
        }
        turn
    }

    /// Take a net's tree off the list.
    fn drop_tree(&mut self, net: usize) -> Tree {
        self.planned.retain(|&other| other != net);
        std::mem::take(&mut self.trees[net])
    }

    /// Find the planned copper that is too close to another net's.
    fn dispute(&self) -> Dispute {
        let places = self.planned.iter().map(|&net| {
            let copper = self.copper(&self.trees[net]);
            (net, self.claims.others(&copper))
        });
        places.filter(|(_, places)| places.len() > 0).collect()
    }

    /// Cut the net that contested the most places for each of its connections.
    fn cut(&mut self, dispute: &Dispute) {
        let load = |net: usize| self.prices.pressure[net] as f64 / self.trees[net].len() as f64;
        let mut nets = dispute.iter();
        let first = nets.next().expect("a dispute has a net");
        let (net, places) = nets.fold(first, |worst, other| {
            let (most, load) = (load(worst.0), load(other.0));
            if load > most || load == most && other.0 < worst.0 {
                other
            } else {
                worst
            }
        });
        self.claims.release(*net);
        let whole = self.drop_tree(*net);
        let tree = self.uncontested(*net, whole, places);
        if !tree.is_empty() {
            let copper = self.copper(&tree);
            self.claims.claim(*net, &copper);
            self.trees[*net] = tree;
            self.planned.push(*net);
        }
    }

    /// Cut a tree at its contested connections and keep the largest part.
    ///
    /// The islands outside the part are given up.
    fn uncontested(&mut self, net: usize, tree: Tree, places: &Contested) -> Tree {
        let islands = &self.problem.nets[net].islands;
        let joined = tree.iter().rev().map(|link| link.island);
        let first =
            (0..islands.len()).filter(|&island| tree.iter().all(|link| link.island != island));
        // Islands may share states; a connection starts from the one that joined first.
        let mut owner = HashMap::new();
        for island in joined.chain(first) {
            owner.extend(islands[island].iter().map(|&state| (state, island)));
        }
        let mut parts: Vec<usize> = (0..islands.len()).collect();
        let mut kept = vec![];
        for link in tree {
            let copper = self.copper(std::slice::from_ref(&link));
            let among = |places: &[(u32, u32)], own: &[u32]| {
                places
                    .iter()
                    .any(|(place, _)| own.binary_search(place).is_ok())
            };
            let Some(&start) = owner.get(&link.states[0]) else {
                continue;
            };
            if among(&places.tracks, &copper.tracks) || among(&places.vias, &copper.vias) {
                continue;
            }
            let (whole, part) = (parts[start], parts[link.island]);
            for other in parts.iter_mut().filter(|other| **other == part) {
                *other = whole;
            }
            owner.extend(copper.tracks.iter().map(|&state| (state, start)));
            kept.push(link);
        }
        let mut sizes = vec![0; parts.len()];
        parts.iter().for_each(|&part| sizes[part] += 1);
        let mut largest = parts[0];
        for &part in &parts {
            if sizes[part] > sizes[largest] {
                largest = part;
            }
        }
        for (given_up, &part) in self.given_up[net].iter_mut().zip(&parts) {
            *given_up |= part != largest;
        }
        kept.retain(|link| parts[link.island] == largest);
        kept
    }

    /// The copper of some connections.
    fn copper(&self, tree: &[Connection]) -> Copper {
        let area = self.problem.grid.area() as u32;
        let vias = |link: &Connection| {
            let pairs = link.states.windows(2);
            let vias = pairs.filter(|pair| pair[0] % area == pair[1] % area);
            vias.map(|pair| pair[0] % area).collect::<Vec<_>>()
        };
        Copper {
            tracks: tree.iter().flat_map(|link| &link.states).copied().collect(),
            vias: tree.iter().flat_map(vias).collect(),
        }
        .unique()
    }

    /// The cost of a tree without any congestion price, in cells of travel.
    fn length(&self, net: usize, tree: &Tree) -> f64 {
        let (grid, net) = (&self.problem.grid, &self.problem.nets[net]);
        let area = grid.area() as u32;
        let mut total = 0.0;
        for pair in tree.iter().flat_map(|link| link.states.windows(2)) {
            total += match pair[0].abs_diff(pair[1]) {
                apart if apart.is_multiple_of(area) => net.via_cost,
                apart if apart == 1 || apart == grid.columns as u32 => {
                    net.layer_cost[(pair[0] / area) as usize]
                }
                _ => net.layer_cost[(pair[0] / area) as usize] * SQRT_2,
            };
        }
        total
    }

    /// The answer when the nets do not agree.
    ///
    /// Inputs:
    ///     unreachable: a net with no path even alone.
    ///     dispute: the contested places.
    ///     late: whether the time is up.
    fn failure(self, unreachable: Option<usize>, dispute: Dispute, late: bool) -> Answer {
        let contested = dispute.into_iter().map(|(net, places)| {
            let every = places.tracks.iter().chain(&places.vias);
            let mut every: Vec<u32> = every.map(|&(place, _)| place).collect();
            every.sort_unstable();
            every.dedup();
            (net, every)
        });
        Answer {
            out_of_time: late,
            unreachable,
            contested: contested.collect(),
            rounds: self.rounds,
            ..Answer::default()
        }
    }

    /// The answer when the nets that are not left out agree.
    fn agreement(mut self, late: bool) -> Answer {
        let nets = 0..self.problem.nets.len();
        let (planned, left_out): (Vec<_>, Vec<_>) =
            nets.partition(|&net| !self.trees[net].is_empty());
        let open = |net: &usize| self.given_up[*net].contains(&true);
        Answer {
            converged: true,
            out_of_time: late,
            left_out,
            left_open: planned.iter().copied().filter(open).collect(),
            order: self.order(planned),
            trees: self
                .planned
                .iter()
                .map(|&net| (net, std::mem::take(&mut self.trees[net])))
                .collect(),
            rounds: self.rounds,
            ..Answer::default()
        }
    }

    /// Order nets by the islands they leave open, and then by how far the plan pushed
    /// them from their cheapest tree, the least first and the longest first of equals.
    fn order(&self, planned: Vec<usize>) -> Vec<usize> {
        let mut keys: Vec<_> = planned
            .into_iter()
            .map(|net| {
                let open = self.given_up[net].iter().filter(|&&open| open).count();
                let before = self.first_length[net].expect("a planned net had a tree");
                let length = self.length(net, &self.trees[net]);
                let growth = if before == 0.0 { 1.0 } else { length / before };
                // Python rounds the exact value to the decimal number nearest to it.
                let growth: f64 = format!("{growth:.9}").parse().expect("a number");
                (open, growth, before, net)
            })
            .collect();
        keys.sort_by(|one, other| {
            let names = |net: usize| &self.problem.nets[net].name;
            (one.0.cmp(&other.0))
                .then(one.1.total_cmp(&other.1))
                .then(other.2.total_cmp(&one.2))
                .then_with(|| names(one.3).cmp(names(other.3)))
        });
        keys.into_iter().map(|(.., net)| net).collect()
    }
}

/// How the turn of a net ended.
enum Turn {
    /// It has a new tree.
    Planned,
    /// It has no tree.
    Unreachable,
    /// The time was up. It keeps the tree it had.
    Late,
}

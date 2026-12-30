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
use crate::congestion::{Congestion, Contested};
use crate::pockets::Pockets;
use crate::problem::Problem;
use crate::tree_growth::{Tree, TreeGrowth};

/// The contested nets with their places.
type Dispute = Vec<(usize, Contested)>;

/// How the turn of a net ended.
enum Turn {
    /// It has a new tree.
    Planned,
    /// It has no tree.
    Unreachable,
    /// The time was up. It keeps the tree it had.
    Late,
}

/// Plans every net together: each round plans the nets again that are too close to
/// another at the current prices and raises the price of the places they contest.
pub struct NegotiatedPlan<'a> {
    problem: &'a Problem,
    clock: &'a mut PlanningClock,
    growth: TreeGrowth<'a>,
    congestion: Congestion<'a>,
    /// The tree of each net, empty without one.
    trees: Vec<Tree>,
    /// The nets with a tree in the order they got it.
    planned: Vec<usize>,
    /// Length of the first tree that each net had.
    first_length: Vec<Option<f64>>,
    /// Whether each island of each net is left open.
    given_up: Vec<Vec<bool>>,
    /// Contested places after each round.
    rounds: Vec<usize>,
}

impl<'a> NegotiatedPlan<'a> {
    /// Prepare to plan a problem until the clock ends it.
    pub fn new(problem: &'a Problem, clock: &'a mut PlanningClock) -> Self {
        let (grid, nets) = (&problem.grid, &problem.nets);
        let mut pockets = Pockets::new(grid);
        Self {
            problem,
            clock,
            growth: TreeGrowth::new(grid, problem.leave_out),
            congestion: Congestion::new(grid, nets.len()),
            trees: nets.iter().map(|_| Tree::new()).collect(),
            planned: vec![],
            first_length: vec![None; nets.len()],
            given_up: nets.iter().map(|net| pockets.walled_in(net)).collect(),
            rounds: vec![],
        }
    }

    /// Negotiate until no two nets are too close.
    pub fn negotiate(mut self) -> Answer {
        let leave_out = self.problem.leave_out;
        let walled = self.given_up.iter().position(|open| open.contains(&true));
        if !leave_out && walled.is_some() {
            return self.failure(walled, vec![], false);
        }
        let mut waiting: Vec<usize> = (0..self.problem.nets.len()).collect();
        let mut late = false;
        while !waiting.is_empty() && !late {
            for net in waiting {
                match self.take_turn(net) {
                    Turn::Unreachable if !leave_out => {
                        return self.failure(Some(net), vec![], false);
                    }
                    Turn::Planned | Turn::Unreachable => (),
                    Turn::Late => {
                        late = true;
                        break;
                    }
                }
            }
            let mut dispute = self.dispute();
            self.rounds.push(self.congestion.rise(&dispute));
            if !leave_out && (late || !dispute.is_empty() && self.congestion.settled()) {
                return self.failure(None, dispute, late);
            }
            while !dispute.is_empty() && (late || self.congestion.settled()) {
                self.cut(&dispute);
                dispute = self.dispute();
                if !late {
                    self.congestion.forget();
                }
            }
            waiting = dispute.into_iter().map(|(net, _)| net).collect();
            waiting.sort_unstable();
        }
        self.agreement(late)
    }

    /// Plan a net again at the current prices.
    fn take_turn(&mut self, net: usize) -> Turn {
        self.congestion.release(net);
        let tree = self.growth.grow(
            &self.problem.nets[net],
            &self.congestion,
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
            self.congestion.claim(net, &self.trees[net]);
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
        let places = self
            .planned
            .iter()
            .map(|&net| (net, self.congestion.others(net)));
        places.filter(|(_, places)| places.len() > 0).collect()
    }

    /// Cut the net that contested the most places for each of its connections.
    fn cut(&mut self, dispute: &Dispute) {
        let load = |net: usize| self.congestion.pressure[net] as f64 / self.trees[net].len() as f64;
        let worst = dispute.iter().max_by(|(one, _), (other, _)| {
            load(*one).total_cmp(&load(*other)).then(other.cmp(one))
        });
        let &(net, ref places) = worst.expect("a dispute has a net");
        self.congestion.release(net);
        let whole = self.drop_tree(net);
        let tree = self.uncontested(net, whole, places);
        if !tree.is_empty() {
            self.congestion.claim(net, &tree);
            self.trees[net] = tree;
            self.planned.push(net);
        }
    }

    /// Cut a tree at its contested connections and keep the largest part.
    ///
    /// The islands outside the part are given up.
    fn uncontested(&mut self, net: usize, mut tree: Tree, places: &Contested) -> Tree {
        let grid = &self.problem.grid;
        let islands = &self.problem.nets[net].islands;
        let joined: Vec<usize> = tree.iter().rev().map(|link| link.island).collect();
        let first = (0..islands.len()).filter(|island| !joined.contains(island));
        // Islands may share places; a connection starts from the one that joined first.
        let mut owner = HashMap::new();
        for island in joined.iter().copied().chain(first) {
            owner.extend(islands[island].iter().map(|&place| (place, island)));
        }
        let mut parts: Vec<usize> = (0..islands.len()).collect();
        tree.retain(|link| {
            let Some(&start) = owner.get(&link.places[0]) else {
                return false;
            };
            if link
                .places
                .iter()
                .any(|&place| Contested::has(&places.tracks, place))
                || link
                    .vias(grid)
                    .any(|cell| Contested::has(&places.vias, cell))
            {
                return false;
            }
            let (whole, part) = (parts[start], parts[link.island]);
            for other in parts.iter_mut().filter(|other| **other == part) {
                *other = whole;
            }
            owner.extend(link.places.iter().map(|&place| (place, start)));
            true
        });
        let size = |part: usize| parts.iter().filter(|&&other| other == part).count();
        let (_, largest) = (parts.iter().enumerate())
            .max_by_key(|&(island, &part)| (size(part), std::cmp::Reverse(island)))
            .expect("a net has an island");
        for (given_up, part) in self.given_up[net].iter_mut().zip(&parts) {
            *given_up |= part != largest;
        }
        tree.retain(|link| parts[link.island] == *largest);
        tree
    }

    /// The cost of a tree without any congestion price, in cells of travel.
    fn length(&self, net: usize, tree: &Tree) -> f64 {
        let (grid, net) = (&self.problem.grid, &self.problem.nets[net]);
        let mut total = 0.0;
        for pair in tree.iter().flat_map(|link| link.places.windows(2)) {
            let [(layer, from), (_, to)] = [pair[0], pair[1]].map(|place| grid.split(place));
            // Python compares the numbers of the states: with two columns, one of the
            // two diagonals counts as straight.
            let apart = grid.state(from).abs_diff(grid.state(to)) as usize;
            total += if apart == 0 {
                net.via_cost
            } else if apart == 1 || apart == grid.columns {
                net.layer_cost[layer]
            } else {
                net.layer_cost[layer] * SQRT_2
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
            let both = places.tracks.iter().chain(&places.vias);
            let mut both: Vec<u32> = both.map(|&(place, _)| place).collect();
            both.sort_unstable();
            both.dedup();
            (net, both)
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
            trees: (self.planned.iter())
                .map(|&net| (net, std::mem::take(&mut self.trees[net])))
                .collect(),
            rounds: self.rounds,
            ..Answer::default()
        }
    }

    /// Order nets by the islands they leave open, and then by how far the plan pushed
    /// them from their first tree, the least first and the longest first of equals.
    fn order(&self, mut planned: Vec<usize>) -> Vec<usize> {
        let key = |net: usize| {
            let open = self.given_up[net].iter().filter(|&&open| open).count();
            let before = self.first_length[net].expect("a planned net had a tree");
            let length = self.length(net, &self.trees[net]);
            let growth = if before == 0.0 { 1.0 } else { length / before };
            // Python rounds the exact value to the decimal number nearest to it.
            let growth: f64 = format!("{growth:.9}").parse().expect("a number");
            (open, growth, before, &self.problem.nets[net].name)
        };
        planned.sort_by(|&one, &other| {
            let (one, other) = (key(one), key(other));
            (one.0.cmp(&other.0))
                .then(one.1.total_cmp(&other.1))
                .then(other.2.total_cmp(&one.2))
                .then(one.3.cmp(other.3))
        });
        planned
    }
}

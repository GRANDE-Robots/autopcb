//! tree_growth.rs: plan the connections that join the islands of one net on a grid.
//!
//! Copyright: GRANDE Robots and Aaron John Sabu

use crate::approach::Approach;
use crate::clock::PlanningClock;
use crate::congestion::Congestion;
use crate::grid::Grid;
use crate::problem::PlanningNet;
use crate::search::Search;

/// One planned connection of a net.
pub struct Connection {
    /// Index of the island that this connection joins to the tree.
    pub island: usize,
    /// Path from the tree built so far to the island.
    pub places: Vec<u32>,
}

impl Connection {
    /// The cells where the path changes the layer.
    pub fn vias(&self, grid: &Grid) -> impl Iterator<Item = u32> {
        let area = grid.area as u32;
        let steps = self.places.windows(2);
        let vias = steps.filter(move |step| step[0].abs_diff(step[1]).is_multiple_of(area));
        vias.map(move |step| step[0] % area)
    }
}

/// The connections of a net in the order they were made.
pub type Tree = Vec<Connection>;

/// Joins the islands of a net one by one, each time by the cheapest connection.
///
/// One search by the A* method serves the whole tree: the copper of each connection
/// becomes another place to start from, and the costs found so far stay.
pub struct TreeGrowth<'a> {
    grid: &'a Grid,
    leave_out: bool,
    search: Search<'a>,
}

impl<'a> TreeGrowth<'a> {
    /// Prepare to grow trees on one grid.
    ///
    /// Inputs:
    ///     leave_out: whether islands may be left open.
    pub fn new(grid: &'a Grid, leave_out: bool) -> Self {
        let search = Search::new(grid);
        Self {
            grid,
            leave_out,
            search,
        }
    }

    /// Plan the tree of a net.
    ///
    /// Inputs:
    ///     congestion: the surroundings of the other nets' copper and their price.
    ///     clock: tells whether the time for planning is used up.
    ///     given_up: whether to leave each island open. Those without a path join them.
    /// Outputs:
    ///     The connections, or None when there are none, an island may not be left open
    ///     or the time is up.
    pub fn grow(
        &mut self,
        net: &PlanningNet,
        congestion: &Congestion,
        clock: &mut PlanningClock,
        given_up: &mut [bool],
    ) -> Option<Tree> {
        let islands = 0..net.islands.len();
        let mut waiting: Vec<usize> = islands.filter(|&island| !given_up[island]).collect();
        let mut ahead = Approach::new(self.grid, net);
        while !waiting.is_empty() {
            let root = waiting.remove(0);
            let tree = self.join(net, root, &mut waiting, &mut ahead, congestion, clock);
            self.search.clear();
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

    /// Join islands to one of them until no other can be reached or the time is up.
    ///
    /// Inputs:
    ///     root: the island to start from.
    ///     waiting: the others, rising. Those that are joined go.
    ///     ahead: estimates for the net.
    fn join(
        &mut self,
        net: &PlanningNet,
        root: usize,
        waiting: &mut Vec<usize>,
        ahead: &mut Approach,
        congestion: &Congestion,
        clock: &mut PlanningClock,
    ) -> Tree {
        let mut tree = Tree::new();
        let mut settled = 0_u32;
        ahead.aim(waiting);
        self.search.aim(net, waiting);
        self.search.start(&net.islands[root], ahead);
        while !waiting.is_empty() {
            let Some((place, value)) = self.search.next(ahead) else {
                break;
            };
            if self.search.is_goal(place) {
                let mut path = self.search.path_to(place);
                let mut begin = path.clone();
                let here = |island: &mut usize| net.islands[*island].binary_search(&place).is_ok();
                for island in waiting.extract_if(.., here) {
                    begin.extend(&net.islands[island]);
                    let places = std::mem::replace(&mut path, vec![place]);
                    tree.push(Connection { island, places });
                }
                ahead.aim(waiting);
                self.search.aim(net, waiting);
                self.search.start(&begin, ahead);
            } else {
                if settled.is_multiple_of(1024) && clock.is_up() {
                    break;
                }
                settled += 1;
                self.search.settle(place, value, net, congestion, ahead);
            }
        }
        tree
    }
}

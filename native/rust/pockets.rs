//! pockets.rs: find the islands of a net that are walled in.
//!
//! Copyright: GRANDE Robots and Aaron John Sabu

use crate::grid::Grid;
use crate::mask::Mask;
use crate::problem::PlanningNet;

/// Looks for small closed parts of the grid around the islands of a net.
///
/// A search from outside would visit the whole grid before it gave up.
pub struct Pockets<'a> {
    grid: &'a Grid,
    /// Places where the tracks of the net may go.
    open: Mask,
    /// Places of the pocket that is looked at.
    reached: Mask,
}

impl<'a> Pockets<'a> {
    /// Most places of a pocket beyond those of the island that it is found from.
    const MOST: usize = 1024;

    /// Prepare to look at nets on one grid.
    pub fn new(grid: &'a Grid) -> Self {
        let (open, reached) = (Mask::new(grid.places()), Mask::new(grid.places()));
        Self {
            grid,
            open,
            reached,
        }
    }

    /// Find islands of a net with no way to most of the others.
    ///
    /// Outputs:
    ///     Whether each island is outside the largest group: one in a pocket, or the
    ///     group of those in none.
    pub fn walled_in(&mut self, net: &PlanningNet) -> Vec<bool> {
        self.open.copy(&net.free);
        for &place in net.islands.iter().flatten() {
            self.open.insert(place);
        }
        // The group of the islands in no pocket, then the pockets.
        let mut groups = vec![vec![true; net.islands.len()]];
        for index in 0..net.islands.len() {
            if groups[0][index]
                && let Some(group) = self.pocket(net, index)
            {
                for (free, inside) in groups[0].iter_mut().zip(&group) {
                    *free &= !inside;
                }
                groups.push(group);
            }
        }
        let size = |group: &Vec<bool>| group.iter().filter(|&&inside| inside).count();
        // The last of equals is taken, which is the first here.
        let largest = groups.iter().rev().max_by_key(|group| size(group));
        largest
            .expect("a group")
            .iter()
            .map(|&inside| !inside)
            .collect()
    }

    /// The islands in the pocket around one of them.
    ///
    /// Outputs:
    ///     Whether each island is in it, or None when more than `MOST` other places can be
    ///     reached.
    fn pocket(&mut self, net: &PlanningNet, index: usize) -> Option<Vec<bool>> {
        let (area, stride) = (self.grid.area, self.grid.stride);
        let mut places = net.islands[index].clone();
        let most = places.len() + Self::MOST;
        for &place in &places {
            self.reached.insert(place);
        }
        let mut looked_at = 0;
        while looked_at < places.len() && places.len() <= most {
            let place = places[looked_at];
            looked_at += 1;
            let mut visit = |next: usize| {
                if self.open.contains(next as u32) && !self.reached.contains(next as u32) {
                    self.reached.insert(next as u32);
                    places.push(next as u32);
                }
            };
            for first in [
                place as usize - stride,
                place as usize,
                place as usize + stride,
            ] {
                (first - 1..=first + 1).for_each(&mut visit);
            }
            let cell = place as usize % area;
            if net.via_free.contains(cell as u32) {
                (0..self.grid.layers).for_each(|layer| visit(layer * area + cell));
            }
        }
        let inside = |island: &Vec<u32>| island.iter().any(|&place| self.reached.contains(place));
        let group = (places.len() <= most).then(|| {
            let mut group: Vec<bool> = net.islands.iter().map(inside).collect();
            group[index] = true;
            group
        });
        for place in places {
            self.reached.remove(place);
        }
        group
    }
}

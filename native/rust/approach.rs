//! approach.rs: estimate the cost of the way to the nearest waiting island.
//!
//! Copyright: GRANDE Robots and Aaron John Sabu

use std::f64::consts::SQRT_2;

use crate::grid::Grid;
use crate::problem::PlanningNet;

/// What a diagonal step costs beyond a straight one of the same number of columns.
const DIAGONAL: f64 = SQRT_2 - 1.0;

/// The columns and rows that an island covers.
#[derive(Clone, Copy)]
struct Frame {
    left: i32,
    right: i32,
    top: i32,
    bottom: i32,
}

/// The estimated cost of the way from a cell to the nearest waiting island.
pub struct Approach {
    /// The box of each island of the net; none for one without places.
    islands: Vec<Option<Frame>>,
    /// The boxes of the islands that wait.
    waiting: Vec<Frame>,
    /// Cost of a cell of travel.
    travel: f64,
    /// Whether every estimate is 0.
    idle: bool,
}

impl Approach {
    /// Islands left above which the nearest is close by and needs no estimate.
    const FEW: usize = 12;

    /// Draw the boxes around the islands of a net.
    pub fn new(grid: &Grid, net: &PlanningNet) -> Self {
        let frame = |island: &Vec<u32>| {
            let cells = island.iter().map(|&place| place as usize % grid.area);
            cells.fold(None, |frame: Option<Frame>, cell| {
                let (x, y) = ((cell % grid.stride) as i32, (cell / grid.stride) as i32);
                let start = Frame {
                    left: x,
                    right: x,
                    top: y,
                    bottom: y,
                };
                let frame = frame.unwrap_or(start);
                Some(Frame {
                    left: frame.left.min(x),
                    right: frame.right.max(x),
                    top: frame.top.min(y),
                    bottom: frame.bottom.max(y),
                })
            })
        };
        Self {
            islands: net.islands.iter().map(frame).collect(),
            waiting: vec![],
            travel: net.layer_cost.iter().copied().fold(f64::INFINITY, f64::min),
            idle: false,
        }
    }

    /// Lead to some of the islands from now on.
    pub fn aim(&mut self, waiting: &[usize]) {
        self.idle = waiting.len() > Self::FEW;
        self.waiting.clear();
        self.waiting
            .extend(waiting.iter().filter_map(|&island| self.islands[island]));
    }

    /// The estimate at a column and row of the grid with its frame.
    pub fn at(&self, column: i32, row: i32) -> f64 {
        if self.idle {
            return 0.0;
        }
        let nearest = self.waiting.iter().fold(f64::INFINITY, |nearest, island| {
            let across = (island.left - column).max(column - island.right).max(0);
            let down = (island.top - row).max(row - island.bottom).max(0);
            let way = f64::from(across.max(down)) + DIAGONAL * f64::from(across.min(down));
            if way < nearest { way } else { nearest }
        });
        nearest * self.travel
    }
}

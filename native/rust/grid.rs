//! grid.rs: the size and spacing of the planning grid.
//!
//! Copyright: GRANDE Robots and Aaron John Sabu

/// A grid of cells on layers.
///
/// A state is one cell on one layer: `layer * columns * rows + row * columns + column`.
pub struct Grid {
    pub columns: usize,
    pub rows: usize,
    pub layers: usize,
    /// Centre spacing that two tracks of different nets must exceed, in cells.
    pub track_reach: f64,
    /// Centre spacing of a via and another net's track, in cells.
    pub via_track_reach: f64,
    /// Centre spacing of two nets' vias, in cells.
    pub via_reach: f64,
}

impl Grid {
    /// Cells on one layer.
    pub fn area(&self) -> usize {
        self.columns * self.rows
    }

    /// States on all layers.
    pub fn states(&self) -> usize {
        self.area() * self.layers
    }

    /// Column and row offsets no farther than a reach.
    pub fn disc(reach: f64) -> Vec<(isize, isize)> {
        let most = reach.ceil() as isize;
        let span = move || -most..=most;
        span()
            .flat_map(|dx| span().map(move |dy| (dx, dy)))
            .filter(|&(dx, dy)| ((dx * dx + dy * dy) as f64).sqrt() <= reach + 1e-9)
            .collect()
    }

    /// The cells at some offsets from a cell that are on the grid.
    pub fn around(&self, cell: usize, offsets: &[(isize, isize)]) -> impl Iterator<Item = usize> {
        let (column, row) = (cell % self.columns, cell / self.columns);
        offsets.iter().filter_map(move |&(dx, dy)| {
            let x = column.checked_add_signed(dx)?;
            let y = row.checked_add_signed(dy)?;
            (x < self.columns && y < self.rows).then(|| y * self.columns + x)
        })
    }
}

//! grid.rs: the planning grid with a frame around it.
//!
//! Copyright: GRANDE Robots and Aaron John Sabu

/// The size and spacing of a grid of cells on layers.
///
/// The files number a state `layer * columns * rows + row * columns + column`. The
/// planner numbers the same cells as places of a grid with a frame around each layer,
/// so wide that no step and no disc around a cell leaves it. Both numbers sort alike. A
/// cell for vias has the number of its place on the first layer.
pub struct Grid {
    pub columns: usize,
    pub layers: usize,
    /// Places from one row to the next.
    pub stride: usize,
    /// Places from one layer to the next.
    pub area: usize,
    /// Offsets that a track keeps the tracks of other nets away from.
    pub track_disc: Vec<isize>,
    /// Offsets that a via keeps the tracks of other nets away from, and a track the vias.
    pub mixed_disc: Vec<isize>,
    /// Offsets that a via keeps the vias of other nets away from.
    pub via_disc: Vec<isize>,
    rows: usize,
    frame: usize,
}

impl Grid {
    /// Describe a grid.
    ///
    /// Inputs:
    ///     size: number of columns, rows and layers.
    ///     reach: centre spacing in cells that two tracks, a via and a track, and two
    ///         vias of different nets must exceed.
    pub fn new([columns, rows, layers]: [usize; 3], reach: [f64; 3]) -> Self {
        let frame = reach.into_iter().fold(1.0, f64::max).ceil() as usize;
        let stride = columns + 2 * frame;
        let [track_disc, mixed_disc, via_disc] = reach.map(|reach| Self::disc(reach, stride));
        Self {
            columns,
            layers,
            stride,
            area: stride * (rows + 2 * frame),
            track_disc,
            mixed_disc,
            via_disc,
            rows,
            frame,
        }
    }

    /// Offsets of the cells no farther than a reach.
    fn disc(reach: f64, stride: usize) -> Vec<isize> {
        let most = reach.ceil() as isize;
        let square = (-most..=most).flat_map(|dy| (-most..=most).map(move |dx| (dx, dy)));
        square
            .filter(|(dx, dy)| ((dx * dx + dy * dy) as f64).sqrt() <= reach + 1e-9)
            .map(|(dx, dy)| dy * stride as isize + dx)
            .collect()
    }

    /// Places on all layers.
    pub fn places(&self) -> usize {
        self.area * self.layers
    }

    /// The place of a state.
    pub fn place(&self, state: u32) -> u32 {
        let (row, column) = (state as usize / self.columns, state as usize % self.columns);
        (self.row(row) + column) as u32
    }

    /// The state of a place.
    pub fn state(&self, place: u32) -> u32 {
        let (layer, cell) = self.split(place);
        let (column, row) = self.position(cell);
        let row = layer * self.rows + row as usize - self.frame;
        (row * self.columns + column as usize - self.frame) as u32
    }

    /// The layer and the cell of a place.
    pub fn split(&self, place: u32) -> (usize, u32) {
        let area = self.area as u32;
        ((place / area) as usize, place % area)
    }

    /// The column and row of a cell, counted from the edge of the frame.
    pub fn position(&self, cell: u32) -> (i32, i32) {
        let stride = self.stride as u32;
        ((cell % stride) as i32, (cell / stride) as i32)
    }

    /// The first place of a row, with the rows of all layers counted as one list.
    pub fn row(&self, row: usize) -> usize {
        let (layer, row) = (row / self.rows, row % self.rows);
        layer * self.area + (row + self.frame) * self.stride + self.frame
    }
}

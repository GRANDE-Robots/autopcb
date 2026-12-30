//! problem.rs: read a planning problem.
//!
//! Copyright: GRANDE Robots and Aaron John Sabu

use std::error::Error;
use std::io::BufRead;
use std::str::FromStr;

use crate::grid::Grid;

/// One net on the planning grid.
pub struct PlanningNet {
    pub name: String,
    /// Cost of one via, in cells of travel.
    pub via_cost: f64,
    /// Cost of a cell of travel on each layer.
    pub layer_cost: Vec<f64>,
    /// States of each group of pads or copper that is already joined, rising.
    pub islands: Vec<Vec<u32>>,
    /// Whether the track centre may not go to a state.
    pub blocked: Vec<bool>,
    /// Whether no via may be placed at a cell.
    pub via_blocked: Vec<bool>,
}

/// What `NegotiatedPlan` plans.
pub struct Problem {
    pub grid: Grid,
    /// Whether connections that do not fit may be left out.
    pub leave_out: bool,
    pub nets: Vec<PlanningNet>,
}

/// Reads the lines of a problem.
pub struct ProblemReader<R> {
    input: R,
    line: Vec<u8>,
}

impl<R: BufRead> ProblemReader<R> {
    /// Read from a buffered input.
    pub fn new(input: R) -> Self {
        let line = Vec::new();
        Self { input, line }
    }

    /// Read the whole problem.
    pub fn read(mut self) -> Result<Problem, Box<dyn Error>> {
        self.next("problem")?;
        let size = self.numbers::<usize>("grid")?;
        let reach = self.numbers::<f64>("reach")?;
        let (&[columns, rows, layers], &[track_reach, via_track_reach, via_reach]) =
            (&size[..], &reach[..])
        else {
            return Err("the grid needs three sizes and three reaches".into());
        };
        let grid = Grid {
            columns,
            rows,
            layers,
            track_reach,
            via_track_reach,
            via_reach,
        };
        let leave_out = self.number::<u8>("leave_out")? == 1;
        let count = self.number::<usize>("nets")?;
        let nets = (0..count).map(|_| self.net()).collect::<Result<_, _>>()?;
        Ok(Problem {
            grid,
            leave_out,
            nets,
        })
    }

    /// Read the lines of a net.
    fn net(&mut self) -> Result<PlanningNet, Box<dyn Error>> {
        let name = self.text("net")?.to_owned();
        let via_cost = self.number("via_cost")?;
        let layer_cost = self.numbers("layer_cost")?;
        let count = self.number::<usize>("islands")?;
        let islands = (0..count)
            .map(|_| self.numbers("island"))
            .collect::<Result<_, _>>()?;
        Ok(PlanningNet {
            name,
            via_cost,
            layer_cost,
            islands,
            blocked: self.marks("blocked")?,
            via_blocked: self.marks("via_blocked")?,
        })
    }

    /// The values on the next line, which starts with a word.
    fn next(&mut self, word: &str) -> Result<&[u8], Box<dyn Error>> {
        self.line.clear();
        self.input.read_until(b'\n', &mut self.line)?;
        let line = self.line.strip_suffix(b"\n").unwrap_or(&self.line);
        let values = line.strip_prefix(word.as_bytes());
        let values = values.ok_or_else(|| format!("a line `{word}` is missing"))?;
        Ok(values.strip_prefix(b" ").unwrap_or(values))
    }

    /// The values on the next line as text.
    fn text(&mut self, word: &str) -> Result<&str, Box<dyn Error>> {
        Ok(std::str::from_utf8(self.next(word)?)?)
    }

    /// The numbers on the next line.
    fn numbers<T: FromStr<Err: Error + 'static>>(
        &mut self,
        word: &str,
    ) -> Result<Vec<T>, Box<dyn Error>> {
        let values = self.text(word)?.split_ascii_whitespace();
        Ok(values.map(str::parse).collect::<Result<_, _>>()?)
    }

    /// The single number on the next line.
    fn number<T: FromStr<Err: Error + 'static>>(
        &mut self,
        word: &str,
    ) -> Result<T, Box<dyn Error>> {
        Ok(self.text(word)?.parse()?)
    }

    /// The marks on the next line, true for `#`.
    fn marks(&mut self, word: &str) -> Result<Vec<bool>, Box<dyn Error>> {
        Ok(self.next(word)?.iter().map(|&mark| mark == b'#').collect())
    }
}

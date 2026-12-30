//! answer.rs: write the outcome of planning a set of nets together.
//!
//! Copyright: GRANDE Robots and Aaron John Sabu

use std::fmt::{self, Display, Formatter};

use crate::tree_growth::Tree;

/// The outcome of a negotiation. A net is its place in the problem.
#[derive(Default)]
pub struct Answer {
    /// Whether every net that is not left out has a tree and no two are too close.
    pub converged: bool,
    /// Whether the time for planning ended the rounds.
    pub out_of_time: bool,
    /// Contested places after each round.
    pub rounds: Vec<usize>,
    /// A net with no path even alone.
    pub unreachable: Option<usize>,
    /// Nets from the one that gave way least to the one that gave way most.
    pub order: Vec<usize>,
    /// Nets without a tree.
    pub left_out: Vec<usize>,
    /// Nets whose tree misses some of their islands.
    pub left_open: Vec<usize>,
    /// Planned nets with their connections.
    pub trees: Vec<(usize, Tree)>,
    /// Contested places of nets when the rounds ended without agreement, rising.
    pub contested: Vec<(usize, Vec<u32>)>,
}

/// A line of a word and the values that belong to it.
struct Line<'a, T>(&'a str, &'a [T]);

impl<T: Display> Display for Line<'_, T> {
    /// Write the line with its line feed.
    fn fmt(&self, text: &mut Formatter) -> fmt::Result {
        write!(text, "{}", self.0)?;
        self.1
            .iter()
            .try_for_each(|value| write!(text, " {value}"))?;
        writeln!(text)
    }
}

impl Display for Answer {
    /// Write the answer in the format that `native/README.md` describes.
    fn fmt(&self, text: &mut Formatter) -> fmt::Result {
        writeln!(text, "answer 1")?;
        writeln!(text, "converged {}", u8::from(self.converged))?;
        writeln!(text, "out_of_time {}", u8::from(self.out_of_time))?;
        write!(text, "{}", Line("rounds", &self.rounds))?;
        write!(text, "{}", Line("unreachable", self.unreachable.as_slice()))?;
        write!(text, "{}", Line("order", &self.order))?;
        write!(text, "{}", Line("left_out", &self.left_out))?;
        write!(text, "{}", Line("left_open", &self.left_open))?;
        for (net, tree) in &self.trees {
            writeln!(text, "net {net}")?;
            for link in tree {
                write!(text, "connection {}", link.island)?;
                write!(text, "{}", Line("", &link.states))?;
            }
        }
        for (net, places) in &self.contested {
            write!(text, "contested {net}")?;
            write!(text, "{}", Line("", places))?;
        }
        Ok(())
    }
}

//! answer.rs: write the outcome of planning a set of nets together.
//!
//! Copyright: GRANDE Robots and Aaron John Sabu

use std::fmt::Display;

use crate::grid::Grid;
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

impl Answer {
    /// The answer in the format that `native/README.md` describes.
    pub fn text(&self, grid: &Grid) -> String {
        let mut text = "answer 1".to_owned();
        Self::line(&mut text, "converged", [u8::from(self.converged)]);
        Self::line(&mut text, "out_of_time", [u8::from(self.out_of_time)]);
        Self::line(&mut text, "rounds", &self.rounds);
        Self::line(&mut text, "unreachable", self.unreachable);
        Self::line(&mut text, "order", &self.order);
        Self::line(&mut text, "left_out", &self.left_out);
        Self::line(&mut text, "left_open", &self.left_open);
        for (net, tree) in &self.trees {
            Self::line(&mut text, "net", [net]);
            for link in tree {
                Self::line(&mut text, "connection", [link.island]);
                Self::values(
                    &mut text,
                    link.places.iter().map(|&place| grid.state(place)),
                );
            }
        }
        for (net, places) in &self.contested {
            Self::line(&mut text, "contested", [net]);
            Self::values(&mut text, places.iter().map(|&place| grid.state(place)));
        }
        text + "\n"
    }

    /// Start a new line with a word and the values that belong to it.
    fn line<T: Display>(text: &mut String, word: &str, values: impl IntoIterator<Item = T>) {
        text.push('\n');
        text.push_str(word);
        Self::values(text, values);
    }

    /// Add values to a line.
    fn values<T: Display>(text: &mut String, values: impl IntoIterator<Item = T>) {
        for value in values {
            text.push(' ');
            text.push_str(&value.to_string());
        }
    }
}

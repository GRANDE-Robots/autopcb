//! clock.rs: tell when the time for planning is up.
//!
//! Copyright: GRANDE Robots and Aaron John Sabu

use std::time::Instant;

/// A limit of the time, and one of how often it may be looked at.
pub struct PlanningClock {
    started: Instant,
    seconds: f64,
    looks: u64,
}

impl PlanningClock {
    /// Set the limits.
    ///
    /// Inputs:
    ///     started: when the program started.
    ///     seconds: time from the start.
    ///     looks: how often the time may be looked at before it is up.
    pub fn new(started: Instant, seconds: f64, looks: u64) -> Self {
        Self {
            started,
            seconds,
            looks,
        }
    }

    /// Look at the time.
    pub fn is_up(&mut self) -> bool {
        if self.looks == 0 {
            return true;
        }
        self.looks -= 1;
        self.started.elapsed().as_secs_f64() >= self.seconds
    }
}

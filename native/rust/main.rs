//! main.rs: the planner as a program that reads a problem and writes the answer.
//!
//! Copyright: GRANDE Robots and Aaron John Sabu

mod answer;
mod approach;
mod clock;
mod congestion;
mod grid;
mod mask;
mod negotiation;
mod pockets;
mod problem;
mod queue;
mod search;
mod tree_growth;

use std::error::Error;
use std::fs::File;
use std::io::{self, BufReader, Write};
use std::path::PathBuf;
use std::time::Instant;

use clock::PlanningClock;
use negotiation::NegotiatedPlan;
use problem::{Problem, ProblemReader};

/// The command line: what to plan and when to stop.
struct PlannerProgram {
    problem: Option<PathBuf>,
    clock: PlanningClock,
}

impl PlannerProgram {
    /// Read the arguments of the command.
    ///
    /// Inputs:
    ///     started: when the program started.
    fn from_arguments(started: Instant) -> Result<Self, Box<dyn Error>> {
        let (mut problem, mut seconds, mut looks) = (None, f64::INFINITY, u64::MAX);
        let mut arguments = std::env::args_os().skip(1);
        while let Some(argument) = arguments.next() {
            let mut value = || {
                let text = arguments.next().and_then(|text| text.into_string().ok());
                text.ok_or("an option needs a number")
            };
            match argument.to_str() {
                Some("--seconds") => seconds = value()?.parse()?,
                Some("--looks") => looks = value()?.parse()?,
                _ => problem = Some(argument.into()),
            }
        }
        let clock = PlanningClock::new(started, seconds, looks);
        Ok(Self { problem, clock })
    }

    /// Read the problem from the named file, or from standard input.
    fn read(&self) -> Result<Problem, Box<dyn Error>> {
        const BUFFER: usize = 1 << 20;
        match &self.problem {
            Some(path) => {
                ProblemReader::new(BufReader::with_capacity(BUFFER, File::open(path)?)).read()
            }
            None => ProblemReader::new(BufReader::with_capacity(BUFFER, io::stdin())).read(),
        }
    }

    /// Answer the problem on standard output.
    ///
    /// Standard error gets the seconds that reading, planning and writing took.
    fn run(mut self, started: Instant) -> Result<(), Box<dyn Error>> {
        let problem = self.read()?;
        let read = Instant::now();
        let answer = NegotiatedPlan::new(&problem, &mut self.clock).negotiate();
        let planned = Instant::now();
        let mut output = io::stdout().lock();
        output.write_all(answer.text(&problem.grid).as_bytes())?;
        output.flush()?;
        eprintln!(
            "seconds {:.3} {:.3} {:.3}",
            (read - started).as_secs_f64(),
            (planned - read).as_secs_f64(),
            planned.elapsed().as_secs_f64()
        );
        Ok(())
    }
}

/// Start the program.
fn main() -> Result<(), Box<dyn Error>> {
    let started = Instant::now();
    PlannerProgram::from_arguments(started)?.run(started)
}

//! queue.rs: the places that wait in a search, the most promising first.
//!
//! Copyright: GRANDE Robots and Aaron John Sabu

use std::cmp::Ordering;
use std::collections::BinaryHeap;

/// A place that waits in the queue.
#[derive(Clone, Copy)]
pub struct Entry {
    /// Estimated cost of the whole way over the place.
    pub whole: f64,
    /// Cost up to the place.
    pub value: f64,
    pub place: u32,
    /// The entry behind this one in the list of its range, and its own number in the
    /// queue once it is at the front.
    link: u32,
}

impl Entry {
    /// Describe a place.
    pub fn new(whole: f64, value: f64, place: u32) -> Self {
        let link = Queue::NEW;
        Self {
            whole,
            value,
            place,
            link,
        }
    }

    /// Whether this entry comes up before another one: the one with the least estimate,
    /// then the one with the least cost, then the one with the lowest place.
    ///
    /// Which one it is cannot be foreseen, so the comparisons are joined without a branch.
    fn leads(&self, other: &Self) -> bool {
        // Numbers that are not negative sort like their bits, so that the three can be
        // subtracted as one long number, whose borrow is the answer.
        let (_, less) = self.place.overflowing_sub(other.place);
        let [value, whole] = [self.value, self.whole].map(f64::to_bits);
        let (_, less) = value.borrowing_sub(other.value.to_bits(), less);
        let (_, less) = whole.borrowing_sub(other.whole.to_bits(), less);
        less
    }
}

impl PartialEq for Entry {
    /// Compare as `cmp` does.
    fn eq(&self, other: &Self) -> bool {
        self.cmp(other).is_eq()
    }
}

impl Eq for Entry {}

impl PartialOrd for Entry {
    /// Compare as `cmp` does.
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }

    /// Whether the other entry does not come up later. The heap asks only this.
    fn le(&self, other: &Self) -> bool {
        !self.leads(other)
    }

    /// Whether the other entry comes up earlier. Sorting asks only this.
    fn lt(&self, other: &Self) -> bool {
        other.leads(self)
    }
}

impl Ord for Entry {
    /// The entry that comes up first is the greatest, as the heap wants it.
    fn cmp(&self, other: &Self) -> Ordering {
        self.leads(other).cmp(&other.leads(self))
    }
}

/// A queue whose entries are in full order only where they come up next.
///
/// The estimates are split into ranges. The entries of each later range are a list
/// without order, which is sorted when its turn comes, so that most dear places never
/// are. Entries that come into the range at the front after that go into a heap.
pub struct Queue {
    /// Entries in order, the first one last.
    front: Vec<Entry>,
    /// Entries that came after the range at the front was sorted.
    fresh: BinaryHeap<Entry>,
    /// The entries of the ranges below this one are at the front.
    bound: usize,
    /// The entries that came into later ranges, also those that left them.
    later: Vec<Entry>,
    /// The first entry of the list of each range.
    heads: Vec<u32>,
    /// One bit for each later range that has entries.
    filled: Vec<u64>,
    /// Number of the first entry since the estimates changed.
    renewed: u32,
}

impl Queue {
    /// The end of a list, and the number of an entry that went straight to the front.
    const NEW: u32 = u32::MAX;
    /// Ranges for the estimates from one power of two to the next, as a power of two.
    const FINE: u32 = 12;
    /// Powers of two that have ranges of their own, from 1 up.
    const OCTAVES: usize = 24;
    const RANGES: usize = Self::OCTAVES << Self::FINE;

    /// Create an empty queue.
    pub fn new() -> Self {
        Self {
            front: vec![],
            fresh: BinaryHeap::new(),
            bound: 0,
            later: vec![],
            heads: vec![Self::NEW; Self::RANGES],
            filled: vec![0; Self::RANGES.div_ceil(64)],
            renewed: 0,
        }
    }

    /// The range of an estimate. A greater estimate never has a lower range.
    fn range(whole: f64) -> usize {
        // The leading bits of a floating-point number are its exponent and then its value.
        let one = 1.0_f64.to_bits() >> (52 - Self::FINE);
        let bits = whole.to_bits() >> (52 - Self::FINE);
        (bits.saturating_sub(one) as usize).min(Self::RANGES - 1)
    }

    /// Add an entry.
    pub fn push(&mut self, entry: Entry) {
        let range = Self::range(entry.whole);
        if range < self.bound {
            self.fresh.push(entry);
        } else {
            let number = self.later.len() as u32;
            let link = std::mem::replace(&mut self.heads[range], number);
            self.later.push(Entry { link, ..entry });
            self.filled[range / 64] |= 1 << (range % 64);
        }
    }

    /// Take the first entry.
    ///
    /// Inputs:
    ///     live: tells whether an entry is still of use. The others are dropped before
    ///         their range is sorted, but not when they get out of date after that.
    /// Outputs:
    ///     The entry and whether its estimate was made after the last call of `renew`.
    pub fn pop(&mut self, live: impl Fn(&Entry) -> bool) -> Option<(Entry, bool)> {
        while self.front.is_empty() && self.fresh.is_empty() {
            let range = self.next()?;
            self.bound = range + 1;
            let mut number = self.take(range);
            while number != Self::NEW {
                let entry = &mut self.later[number as usize];
                let next = std::mem::replace(&mut entry.link, number);
                if live(entry) {
                    self.front.push(*entry);
                }
                number = next;
            }
            self.front.sort_unstable();
        }
        let entry = match (self.front.last(), self.fresh.peek()) {
            (Some(sorted), Some(fresh)) if fresh.leads(sorted) => self.fresh.pop(),
            (None, _) => self.fresh.pop(),
            _ => self.front.pop(),
        }?;
        Some((entry, entry.link >= self.renewed))
    }

    /// The first later range that has entries.
    fn next(&self) -> Option<usize> {
        let mut words = self.filled.iter().enumerate().skip(self.bound / 64);
        let (index, word) = words.find(|(_, word)| **word != 0)?;
        Some(index * 64 + word.trailing_zeros() as usize)
    }

    /// Empty the list of a range.
    ///
    /// Outputs:
    ///     Its first entry.
    fn take(&mut self, range: usize) -> u32 {
        self.filled[range / 64] &= !(1 << (range % 64));
        std::mem::replace(&mut self.heads[range], Self::NEW)
    }

    /// Note that the estimates change from now on, and that entries will come before
    /// those that wait.
    pub fn renew(&mut self) {
        let mut entries = std::mem::take(&mut self.front);
        entries.extend(self.fresh.drain());
        self.bound = 0;
        entries.drain(..).for_each(|entry| self.push(entry));
        self.front = entries;
        self.renewed = self.later.len() as u32;
    }

    /// Drop all entries.
    pub fn clear(&mut self) {
        self.front.clear();
        self.fresh.clear();
        self.bound = 0;
        while let Some(range) = self.next() {
            self.take(range);
            self.bound = range;
        }
        self.bound = 0;
        self.later.clear();
        self.renewed = 0;
    }
}

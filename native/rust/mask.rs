//! mask.rs: a set of places on the grid, one bit for each.
//!
//! Copyright: GRANDE Robots and Aaron John Sabu

use crate::grid::Grid;

/// A set of places.
#[derive(Clone, Default)]
pub struct Mask {
    words: Vec<u64>,
}

impl Mask {
    /// An empty set for some number of places.
    pub fn new(places: usize) -> Self {
        // One word more lets `three` read beyond the last place.
        let words = vec![0; places / 64 + 2];
        Self { words }
    }

    /// The places with the mark `.` for free.
    ///
    /// Inputs:
    ///     places: number of places on the layers that have marks.
    ///     marks: one mark for each state of these layers.
    pub fn free(grid: &Grid, places: usize, marks: &[u8]) -> Self {
        let mut words = Self::new(places).words;
        for (row, marks) in marks.chunks(grid.columns).enumerate() {
            let mut at = grid.row(row);
            for marks in marks.chunks(64) {
                let bits = Self::bits(marks);
                words[at / 64] |= bits << (at % 64);
                words[at / 64 + 1] |= bits >> 1 >> (63 - at % 64);
                at += marks.len();
            }
        }
        Self { words }
    }

    /// One bit for each of up to 64 marks, set for `.`.
    fn bits(marks: &[u8]) -> u64 {
        let (eights, rest) = marks.as_chunks::<8>();
        let single = |bits, &mark: &u8| bits << 1 | u64::from(mark == b'.');
        let rest = rest.iter().rev().fold(0, single);
        eights.iter().rev().fold(rest, |bits, &eight| {
            // The codes of the two marks differ in the lowest bit. The product brings
            // the lowest bits of the eight bytes together in the highest byte.
            let odd = u64::from_le_bytes(eight) & 0x0101_0101_0101_0101;
            bits << 8 | !(odd.wrapping_mul(0x0102_0408_1020_4080) >> 56) & 0xff
        })
    }

    /// Become a copy of another set.
    pub fn copy(&mut self, other: &Self) {
        self.words.clone_from(&other.words);
    }

    /// Take all places out.
    pub fn clear(&mut self) {
        self.words.fill(0);
    }

    /// Add a place.
    pub fn insert(&mut self, place: u32) {
        self.words[place as usize / 64] |= 1 << (place % 64);
    }

    /// Take a place out.
    pub fn remove(&mut self, place: u32) {
        self.words[place as usize / 64] &= !(1 << (place % 64));
    }

    /// Whether a place is in the set.
    pub fn contains(&self, place: u32) -> bool {
        self.words[place as usize / 64] >> (place % 64) & 1 == 1
    }

    /// Which of nine places are in the set, three from each of three rows, in rising
    /// order from the lowest bit up.
    pub fn square(&self, first: usize, stride: usize) -> u32 {
        self.three(first) | self.three(first + stride) << 3 | self.three(first + 2 * stride) << 6
    }

    /// Which of three places in a row are in the set.
    fn three(&self, first: usize) -> u32 {
        let (word, bit) = (first / 64, first % 64);
        (self.words[word] >> bit | self.words[word + 1] << 1 << (63 - bit)) as u32 & 7
    }
}

// Copyright (c) 2026 Takayuki Nagata
// SPDX-License-Identifier: MIT

//! A check of a FAT32 volume that streams its FAT instead of holding it (feature
//! `fat-check`: the card's checker on Linux, which has a few MB free for a FAT that can be
//! as large). `run` goes through:
//! 1. `Volume::mount` (MBR, BPB): its error is the outcome, and nothing is repaired.
//! 2. One pass over the FAT in reads of half the caller's `chunk`: the two copies compared
//!    sector by sector, free entries counted, values that are neither a cluster, the bad
//!    mark nor an end of chain counted, the highest used cluster noted.
//! 3. FSInfo: its three signatures, and its free count against the counted one (a stale
//!    count is a note, which a repair rewrites).
//! 4. The tree from the root, depth first on a stack of `MAX_DEPTH` directories, reading
//!    directories but no file data: each chain's length against the file's size, loops
//!    (Brent's cycle detection, nothing held), first clusters outside the volume, empty
//!    files with a cluster. A walk reads at most as many directory clusters as are used,
//!    so cross-linked directories can't multiply it.
//! 5. Cross-links and lost clusters: the caller's `bitmap` holds a bit for each cluster of
//!    a window of clusters (64 KB: 524,288). Per window, up to the highest used cluster
//!    only, the walk marks the window's clusters of every chain (a second mark is a
//!    cross-link), then the window's FAT entries that are used and unmarked are lost.
//!    Every walk takes the same steps, so the windows add up to what one would find.
//!
//! Repair (`repair`), ordered so that a power cut anywhere leaves something the next run
//! repairs: when lost clusters are the only problem, their entries are freed in every FAT
//! copy (the first copy's sector, then the second's), then FSInfo gets the counted free
//! count and an unknown next-free hint, then the boot sector's dirty bit is cleared. An
//! entry free in one copy only, which a cut between those two writes leaves, counts as
//! used: it is lost, and freed again. With any other problem nothing is freed, FSInfo's
//! counts are set to unknown and the dirty bit stays. Writes that change nothing are
//! skipped; without `repair` nothing is written.

use super::dir::{DELETED, ENTRY};
use super::{
    le32, read, BlockDevice, DirEntry, FatError, Volume, ATTR_LFN, ATTR_VOLUME, ENTRY_MASK,
    EOC_MIN, MAX_CLUSTERS, SECTOR,
};
use crate::fmt::Sink;

/// The FAT's mark of a bad cluster.
pub const BAD_CLUSTER: u32 = 0x0FFF_FFF7;
/// Directories the walk holds at once, the root included; one deeper is `TooDeep`.
pub const MAX_DEPTH: usize = 32;
/// Findings passed to the caller's callback; the counts go on.
pub const MAX_LINES: u32 = 20;
/// The boot sector's byte that Linux's vfat sets bit 0 of while mounted (FAT32).
pub const DIRTY_AT: usize = 0x41;

const FSINFO_LEAD: u32 = 0x4161_5252;
const FSINFO_STRUCT: u32 = 0x6141_7272;
const FSINFO_TRAIL: u32 = 0xAA55_0000;
const BLANK: [u8; 11] = [b' '; 11];
/// Directory entries a sector holds, and FAT entries.
const PER_SECTOR: u32 = (SECTOR / ENTRY) as u32;
const FAT_PER_SECTOR: u32 = (SECTOR / 4) as u32;

/// What a check finds. The problems come first; `Lost` is repaired, `FsinfoFree` is a note.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Kind {
    /// A FAT sector differs between the copies (`cluster`: the sector in the FAT): two
    /// values for an entry, or a used cluster free in one copy (one finding per entry).
    FatMismatch,
    /// A FAT entry that is neither a cluster, the bad mark nor an end of chain.
    BadValue,
    /// FSInfo's signatures are wrong.
    BadFsinfo,
    /// A file's chain ends before its size.
    ShortChain,
    /// A file's chain goes on past its size.
    LongChain,
    /// A chain leads to a free or bad cluster or out of the volume (`value`: where).
    BrokenChain,
    Loop,
    /// An entry's first cluster is outside the volume (or 0, for a directory).
    BadFirst,
    /// A file of size 0 with a cluster.
    EmptyWithCluster,
    /// A directory nested more than `MAX_DEPTH` deep (not entered).
    TooDeep,
    /// The walk read more directory clusters than are used: directories cross-linked
    /// into a tree that never ends (the walk stops).
    TreeTooBig,
    /// A cluster that a second chain uses too.
    CrossLink,
    /// A used cluster that no chain reaches.
    Lost,
    /// FSInfo's free count is not the counted one (`value`: FSInfo's; `cluster`: counted).
    FsinfoFree,
}

pub const KINDS: usize = Kind::FsinfoFree as usize + 1;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Outcome {
    /// Nothing found (a stale FSInfo count and a set dirty bit don't count; with
    /// `repair` both are put right).
    Clean,
    /// Lost clusters, the only finding, were freed.
    Repaired,
    /// Problems found (and, without `repair`, lost clusters).
    Problems,
    /// The volume didn't mount, or the card failed.
    Error(FatError),
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Report {
    pub outcome: Outcome,
    /// Findings by `Kind`, every one counted (the callback gets the first `MAX_LINES`).
    pub counts: [u32; KINDS],
    /// Clusters in the volume.
    pub clusters: u32,
    /// Free clusters counted (after a repair, with those it freed).
    pub free: u32,
    /// FSInfo's free count as found (0xFFFFFFFF: unknown); None without a valid FSInfo.
    pub fsinfo_free: Option<u32>,
    /// The dirty bit was set.
    pub dirty: bool,
    /// Lost clusters freed.
    pub freed: u32,
}

impl Report {
    pub fn count(&self, kind: Kind) -> u32 {
        self.counts[kind as usize]
    }

    /// Findings that block a repair (all but lost clusters and the FSInfo note).
    pub fn problems(&self) -> u32 {
        self.counts[..Kind::Lost as usize].iter().sum()
    }
}

/// One finding, for the caller to print (`put`).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Finding {
    pub kind: Kind,
    /// The directory entry's 8.3 name (blank for the root and the FAT's findings).
    pub name: [u8; 11],
    pub cluster: u32,
    pub value: u32,
}

impl Finding {
    /// The finding as one line, without its end.
    pub fn put(&self, out: &mut dyn Sink) {
        if self.name != BLANK {
            let mut text = [0u8; 12];
            let n = DirEntry {
                name: self.name,
                ..DirEntry::root(0)
            }
            .display_name(&mut text);
            for &b in &text[..n] {
                out.put(b);
            }
            out.put_str(": ");
        }
        let (text, cluster, then) = match self.kind {
            Kind::FatMismatch => ("FAT copies differ in sector ", true, ""),
            Kind::BadValue => ("FAT entry out of range at cluster ", true, ": "),
            Kind::BadFsinfo => ("FSInfo signature wrong", false, ""),
            Kind::ShortChain => ("chain shorter than the size from ", true, ""),
            Kind::LongChain => ("chain longer than the size from ", true, ""),
            Kind::BrokenChain => ("chain broken from ", true, " at "),
            Kind::Loop => ("chain loops from ", true, ""),
            Kind::BadFirst => ("first cluster outside the volume: ", true, ""),
            Kind::EmptyWithCluster => ("empty file with cluster ", true, ""),
            Kind::TooDeep => ("directory too deep at ", true, ""),
            Kind::TreeTooBig => ("directory tree larger than the volume at ", true, ""),
            Kind::CrossLink => ("cross-linked cluster ", true, ""),
            Kind::Lost => ("lost cluster ", true, ""),
            Kind::FsinfoFree => ("free clusters ", true, ", FSInfo said "),
        };
        out.put_str(text);
        if cluster {
            out.put_dec(self.cluster);
        }
        if !then.is_empty() {
            out.put_str(then);
            if self.kind == Kind::BadValue {
                out.put_str("0x");
                out.put_hex(self.value);
            } else {
                out.put_dec(self.value);
            }
        }
    }
}

/// Check the volume on the first partition of `dev`; with `repair`, repair what the module
/// says. `chunk` takes the FAT's reads (at least 2 sectors; half of it for each copy),
/// `bitmap` a window of clusters, a bit each. `found` gets the first `MAX_LINES`
/// findings. Returns the report, and the card unless it didn't mount.
pub fn run<D: BlockDevice>(
    dev: D,
    repair: bool,
    chunk: &mut [u8],
    bitmap: &mut [u8],
    found: &mut dyn FnMut(&Finding),
) -> (Report, Option<D>) {
    assert!(chunk.len() >= 2 * SECTOR && !bitmap.is_empty());
    let mut report = Report {
        outcome: Outcome::Clean,
        counts: [0; KINDS],
        clusters: 0,
        free: 0,
        fsinfo_free: None,
        dirty: false,
        freed: 0,
    };
    let vol = match Volume::mount(dev) {
        Ok(vol) => vol,
        Err(e) => {
            report.outcome = Outcome::Error(e);
            return (report, None);
        }
    };
    report.clusters = vol.cluster_end - 2;
    let mut ck = Checker {
        vol,
        chunk,
        bitmap,
        found,
        report,
        lines: 0,
        used: 0,
        high: 0,
        lo: 0,
        hi: 0,
        first: true,
        budget: 0,
    };
    ck.report.outcome = ck.check(repair).unwrap_or_else(Outcome::Error);
    let Volume { dev, .. } = ck.vol;
    (ck.report, Some(dev))
}

/// A directory being walked: the cluster being read, the chain's clusters from it on, and
/// the next entry.
#[derive(Clone, Copy, Default)]
struct Frame {
    cluster: u32,
    left: u32,
    sector: u32,
    index: u32,
}

/// How a chain ends.
enum Tail {
    End,
    Loop,
    /// At this cluster, whose entry is free, bad or outside the volume.
    Broken(u32),
}

struct Checker<'a, D: BlockDevice> {
    vol: Volume<D>,
    chunk: &'a mut [u8],
    bitmap: &'a mut [u8],
    found: &'a mut dyn FnMut(&Finding),
    report: Report,
    /// Findings passed to `found`.
    lines: u32,
    /// Clusters whose entry isn't free (before a repair).
    used: u32,
    /// The highest of them (0: none).
    high: u32,
    /// The window: clusters lo..hi have a bit in `bitmap`.
    lo: u32,
    hi: u32,
    /// The first window's walk, which reports the chains' problems (the others only mark).
    first: bool,
    /// Directory clusters the walk may still read.
    budget: u32,
}

impl<D: BlockDevice> Checker<'_, D> {
    fn note(&mut self, kind: Kind, name: &[u8; 11], cluster: u32, value: u32) {
        self.report.counts[kind as usize] += 1;
        if self.lines < MAX_LINES {
            self.lines += 1;
            (self.found)(&Finding {
                kind,
                name: *name,
                cluster,
                value,
            });
        }
    }

    fn check(&mut self, repair: bool) -> Result<Outcome, FatError> {
        let part = self.vol.part_lba;
        read(&mut self.vol.dev, part, &mut self.vol.buf)?;
        let dirty = self.vol.buf[DIRTY_AT] & 1 != 0;
        self.report.dirty = dirty;
        self.scan_fat()?;
        let fsinfo = self.fsinfo()?;
        let span = ((self.bitmap.len() as u64) << 3).min(MAX_CLUSTERS as u64) as u32;
        // Windows from cluster 2 to the highest used one (the root's at least)
        let end = (self.high + 1).max(3);
        let mut lo = 2;
        while lo < end {
            self.window(lo, (lo + span).min(end));
            self.walk()?;
            self.lost(false)?;
            lo = self.hi;
        }
        let problems = self.report.problems();
        let lost = self.report.count(Kind::Lost);
        if !repair {
            return Ok(if problems + lost > 0 {
                Outcome::Problems
            } else {
                Outcome::Clean
            });
        }
        if problems > 0 {
            if let Some(lba) = fsinfo {
                self.set_fsinfo(lba, u32::MAX)?;
            }
            return Ok(Outcome::Problems);
        }
        if lost > 0 {
            // The last window's marks are still in the bitmap; the others are walked again
            let last = self.lo;
            self.lost(true)?;
            let mut lo = 2;
            while lo < last {
                self.window(lo, (lo + span).min(end));
                self.walk()?;
                self.lost(true)?;
                lo = self.hi;
            }
        }
        self.report.free += self.report.freed;
        if let Some(lba) = fsinfo {
            self.set_fsinfo(lba, self.report.free)?;
        }
        if dirty {
            read(&mut self.vol.dev, part, &mut self.vol.buf)?;
            self.vol.buf[DIRTY_AT] &= !1;
            self.write(part)?;
        }
        Ok(if self.report.freed > 0 {
            Outcome::Repaired
        } else {
            Outcome::Clean
        })
    }

    fn write(&mut self, lba: u32) -> Result<(), FatError> {
        if self.vol.dev.write(lba, &self.vol.buf) {
            Ok(())
        } else {
            Err(FatError::Io(lba))
        }
    }

    /// FAT sectors `s..s + n` of the first copy into `chunk`'s first half, of the second
    /// (if any) into its second half.
    fn read_fat(&mut self, s: u32, n: u32) -> Result<(), FatError> {
        let half = self.half();
        let bytes = n as usize * SECTOR;
        let lba = self.vol.fat_lba + s;
        read_sectors(&mut self.vol.dev, lba, &mut self.chunk[..bytes])?;
        if self.vol.num_fats == 2 {
            let lba = lba + self.vol.fat_sectors;
            read_sectors(&mut self.vol.dev, lba, &mut self.chunk[half..half + bytes])?;
        }
        Ok(())
    }

    /// Bytes of `chunk` per FAT copy (whole sectors).
    fn half(&self) -> usize {
        (self.chunk.len() / 2) & !(SECTOR - 1)
    }

    /// The entry at byte `at` of the first copy's half, and of the second's (the first's
    /// again with one FAT).
    fn entries(&self, at: usize) -> (u32, u32) {
        let a = le32(self.chunk, at);
        if self.vol.num_fats == 2 {
            (a, le32(self.chunk, self.half() + at))
        } else {
            (a, a)
        }
    }

    /// The whole FAT: copies compared, free entries counted, values checked, the highest
    /// used cluster found.
    fn scan_fat(&mut self) -> Result<(), FatError> {
        let per = (self.half() / SECTOR) as u32;
        let sectors = self.vol.fat_sectors;
        let mut free = 0;
        let mut s = 0;
        while s < sectors {
            let n = per.min(sectors - s);
            self.read_fat(s, n)?;
            for i in 0..n {
                let mut differs = false;
                for j in 0..FAT_PER_SECTOR {
                    let c = ((s + i) << 7) + j;
                    let (a, b) = self.entries(((i << 9) + (j << 2)) as usize);
                    if !self.vol.is_cluster(c) {
                        // The reserved entries 0 and 1, and the FAT's end past the volume
                        differs |= a != b;
                        continue;
                    }
                    let (v, mismatch) = merged(a, b);
                    differs |= mismatch;
                    if v == 0 {
                        free += 1;
                        continue;
                    }
                    self.high = c;
                    if v != BAD_CLUSTER && v < EOC_MIN && !self.vol.is_cluster(v) {
                        self.note(Kind::BadValue, &BLANK, c, v);
                    }
                }
                if differs {
                    self.note(Kind::FatMismatch, &BLANK, s + i, 0);
                }
            }
            s += n;
        }
        self.report.free = free;
        self.used = self.report.clusters - free;
        Ok(())
    }

    /// FSInfo's LBA when it is in the reserved sectors with its signatures (None: the
    /// volume has none, or a broken one, a problem).
    fn fsinfo(&mut self) -> Result<Option<u32>, FatError> {
        let lba = self.vol.fsinfo_lba;
        if lba <= self.vol.part_lba || lba >= self.vol.fat_lba {
            return Ok(None);
        }
        read(&mut self.vol.dev, lba, &mut self.vol.buf)?;
        let b = &self.vol.buf;
        if le32(b, 0) != FSINFO_LEAD
            || le32(b, 484) != FSINFO_STRUCT
            || le32(b, 508) != FSINFO_TRAIL
        {
            self.note(Kind::BadFsinfo, &BLANK, 0, 0);
            return Ok(None);
        }
        let recorded = le32(b, 488);
        self.report.fsinfo_free = Some(recorded);
        if recorded != u32::MAX && recorded != self.report.free {
            self.note(Kind::FsinfoFree, &BLANK, self.report.free, recorded);
        }
        Ok(Some(lba))
    }

    /// FSInfo's free count to `free`, its next-free hint to unknown (unless they are).
    fn set_fsinfo(&mut self, lba: u32, free: u32) -> Result<(), FatError> {
        read(&mut self.vol.dev, lba, &mut self.vol.buf)?;
        if le32(&self.vol.buf, 488) == free && le32(&self.vol.buf, 492) == u32::MAX {
            return Ok(());
        }
        self.vol.buf[488..492].copy_from_slice(&free.to_le_bytes());
        self.vol.buf[492..496].copy_from_slice(&[0xFF; 4]);
        self.write(lba)
    }

    /// Clusters lo..hi get the (cleared) bitmap.
    fn window(&mut self, lo: u32, hi: u32) {
        (self.lo, self.hi, self.first) = (lo, hi, lo == 2);
        let bytes = ((hi - lo + 7) >> 3) as usize;
        self.bitmap[..bytes].fill(0);
    }

    fn marked(&self, c: u32) -> bool {
        let bit = c - self.lo;
        self.bitmap[(bit >> 3) as usize] & (1 << (bit & 7)) != 0
    }

    /// The window's used entries no chain marked: counted, or, with `free`, freed in
    /// every copy (each copy's changed sectors written, the first copy's first).
    fn lost(&mut self, free: bool) -> Result<(), FatError> {
        let per = (self.half() / SECTOR) as u32;
        let last = (self.hi - 1) >> 7;
        let mut s = self.lo >> 7;
        while s <= last {
            let n = per.min(last + 1 - s);
            self.read_fat(s, n)?;
            for i in 0..n {
                let mut changed = [false; 2];
                for j in 0..FAT_PER_SECTOR {
                    let c = ((s + i) << 7) + j;
                    if c < self.lo || c >= self.hi {
                        continue;
                    }
                    let at = ((i << 9) + (j << 2)) as usize;
                    let (a, b) = self.entries(at);
                    let (v, _) = merged(a, b);
                    if v == 0 || v == BAD_CLUSTER {
                        continue;
                    }
                    if self.marked(c) {
                        // Free in one copy only, and in use: not what a repair's cut leaves
                        if (a ^ b) & ENTRY_MASK == v && !free {
                            self.note(Kind::FatMismatch, &BLANK, s + i, c);
                        }
                        continue;
                    }
                    if !free {
                        self.note(Kind::Lost, &BLANK, c, v);
                        continue;
                    }
                    // Free in each copy, its top 4 bits kept
                    let half = self.half();
                    for (copy, (base, e)) in [(0, a), (half, b)].into_iter().enumerate() {
                        if e & ENTRY_MASK != 0 && copy < self.vol.num_fats as usize {
                            self.chunk[base + at..base + at + 4]
                                .copy_from_slice(&(e & !ENTRY_MASK).to_le_bytes());
                            changed[copy] = true;
                        }
                    }
                    self.report.freed += 1;
                }
                for (copy, base) in [(0, 0), (1, self.half())] {
                    if changed[copy] {
                        let lba = self.vol.fat_lba + s + i + copy as u32 * self.vol.fat_sectors;
                        let at = base + ((i as usize) << 9);
                        let sector: &[u8; SECTOR] = self.chunk[at..at + SECTOR].try_into().unwrap();
                        // The volume's cached FAT sector may be this one
                        self.vol.fat_cached = u32::MAX;
                        if !self.vol.dev.write(lba, sector) {
                            return Err(FatError::Io(lba));
                        }
                    }
                }
            }
            s += n;
        }
        Ok(())
    }

    /// Cluster `c`'s successor: Ok(Some(next)), Ok(None) at the end of the chain, Err(())
    /// when the entry is free, bad or outside the volume.
    fn link(&mut self, c: u32) -> Result<Result<Option<u32>, ()>, FatError> {
        let e = self.vol.fat_entry(c)?;
        Ok(if e >= EOC_MIN {
            Ok(None)
        } else if self.vol.is_cluster(e) {
            Ok(Some(e))
        } else {
            Err(())
        })
    }

    /// The chain from `first` (a cluster): how many distinct clusters it has, and how it
    /// ends. Brent's cycle detection: a loop is found within a few rounds of it, with
    /// nothing held but two clusters.
    fn chain(&mut self, first: u32) -> Result<(u32, Tail), FatError> {
        let mut n = 1;
        let (mut tortoise, mut hare) = (first, first);
        let (mut power, mut lam) = (1u32, 0u32);
        loop {
            hare = match self.link(hare)? {
                Ok(Some(c)) => c,
                Ok(None) => return Ok((n, Tail::End)),
                Err(()) => return Ok((n, Tail::Broken(hare))),
            };
            n += 1;
            lam += 1;
            if hare == tortoise {
                break;
            }
            if power == lam {
                (tortoise, power, lam) = (hare, power << 1, 0);
            }
        }
        // A loop of `lam` clusters: the clusters before it are where two walks `lam` apart
        // meet (within a loop every entry is a cluster)
        let (mut a, mut b) = (first, first);
        for _ in 0..lam {
            b = self.vol.fat_entry(b)?;
        }
        let mut mu = 0;
        while a != b {
            a = self.vol.fat_entry(a)?;
            b = self.vol.fat_entry(b)?;
            mu += 1;
        }
        Ok((mu + lam, Tail::Loop))
    }

    /// Mark the window's clusters among the chain's first `len` (from `first`).
    fn mark(&mut self, name: &[u8; 11], first: u32, len: u32) -> Result<(), FatError> {
        let mut c = first;
        for i in 0..len {
            if i > 0 {
                c = self.vol.fat_entry(c)?;
            }
            if c >= self.lo && c < self.hi {
                if self.marked(c) {
                    self.note(Kind::CrossLink, name, c, 0);
                } else {
                    let bit = c - self.lo;
                    self.bitmap[(bit >> 3) as usize] |= 1 << (bit & 7);
                }
            }
        }
        Ok(())
    }

    /// A chain's problems (first window only), then its marks.
    fn follow(&mut self, name: &[u8; 11], first: u32, size: Option<u32>) -> Result<u32, FatError> {
        let (len, tail) = self.chain(first)?;
        if self.first {
            match tail {
                Tail::Loop => self.note(Kind::Loop, name, first, 0),
                Tail::Broken(at) => self.note(Kind::BrokenChain, name, first, at),
                Tail::End => {
                    if let Some(size) = size {
                        let shift = 9 + self.vol.cluster_shift;
                        let needed = ((size as u64 + (1 << shift) - 1) >> shift) as u32;
                        if size == 0 {
                            self.note(Kind::EmptyWithCluster, name, first, 0);
                        } else if len < needed {
                            self.note(Kind::ShortChain, name, first, 0);
                        } else if len > needed {
                            self.note(Kind::LongChain, name, first, 0);
                        }
                    }
                }
            }
        }
        self.mark(name, first, len)?;
        Ok(len)
    }

    /// One more directory cluster to read: false (and the walk stops) past the budget.
    fn spend(&mut self, name: &[u8; 11], c: u32) -> bool {
        if self.budget == 0 {
            if self.first {
                self.note(Kind::TreeTooBig, name, c, 0);
            }
            return false;
        }
        self.budget -= 1;
        true
    }

    /// The tree from the root: every chain followed and marked, directories read.
    fn walk(&mut self) -> Result<(), FatError> {
        let mut stack = [Frame::default(); MAX_DEPTH];
        // A sound tree reads each directory cluster once: the root's first, then as many
        // as are used (the root's own may be free)
        self.budget = self.used;
        let root = self.vol.root;
        let len = self.follow(&BLANK, root, None)?;
        stack[0] = Frame {
            cluster: root,
            left: len,
            ..Frame::default()
        };
        let mut depth = 1;
        let sectors = 1u32 << self.vol.cluster_shift;
        // The sector in the volume's buffer
        let mut loaded = u32::MAX;
        while depth > 0 {
            let f = &mut stack[depth - 1];
            if f.left == 0 {
                depth -= 1;
                continue;
            }
            if f.index == PER_SECTOR {
                (f.index, f.sector) = (0, f.sector + 1);
                if f.sector == sectors {
                    (f.sector, f.left) = (0, f.left - 1);
                    if f.left == 0 {
                        continue;
                    }
                    // Within the chain's distinct clusters: the entry is the next one
                    let next = self.vol.fat_entry(f.cluster)?;
                    f.cluster = next;
                    if !self.spend(&BLANK, next) {
                        return Ok(());
                    }
                }
            }
            let lba = self.vol.cluster_lba(f.cluster) + f.sector;
            let at = f.index as usize * ENTRY;
            f.index += 1;
            if lba != loaded {
                read(&mut self.vol.dev, lba, &mut self.vol.buf)?;
                loaded = lba;
            }
            let e = &self.vol.buf[at..at + ENTRY];
            if e[0] == 0 {
                // The directory's end: its clusters are marked already
                f.left = 0;
                continue;
            }
            if e[0] == DELETED || e[11] == ATTR_LFN || e[11] & ATTR_VOLUME != 0 || e[0] == b'.' {
                continue;
            }
            let d = DirEntry::parse(e, 0, 0, None);
            if !d.is_dir() {
                self.file(&d)?;
            } else if !self.vol.is_cluster(d.cluster) {
                if self.first {
                    self.note(Kind::BadFirst, &d.name, d.cluster, 0);
                }
            } else if depth == MAX_DEPTH {
                if self.first {
                    self.note(Kind::TooDeep, &d.name, d.cluster, 0);
                }
                // Not entered, its own chain marked
                self.follow(&d.name, d.cluster, None)?;
            } else {
                if !self.spend(&d.name, d.cluster) {
                    return Ok(());
                }
                let len = self.follow(&d.name, d.cluster, None)?;
                stack[depth] = Frame {
                    cluster: d.cluster,
                    left: len,
                    ..Frame::default()
                };
                depth += 1;
            }
        }
        Ok(())
    }

    fn file(&mut self, d: &DirEntry) -> Result<(), FatError> {
        let c = d.cluster;
        if c == 0 {
            if d.size != 0 && self.first {
                self.note(Kind::ShortChain, &d.name, 0, 0);
            }
        } else if !self.vol.is_cluster(c) {
            if self.first {
                self.note(Kind::BadFirst, &d.name, c, 0);
            }
        } else {
            self.follow(&d.name, c, Some(d.size))?;
        }
        Ok(())
    }
}

/// An entry's value from the copies' entries `a` and `b` (`b == a` with one copy), and
/// whether they disagree. One that is free in one copy only is what a cut between the
/// copies' writes leaves: the other copy's value, no disagreement.
fn merged(a: u32, b: u32) -> (u32, bool) {
    let (va, vb) = (a & ENTRY_MASK, b & ENTRY_MASK);
    if a == b || va == 0 || vb == 0 {
        (va | vb, false)
    } else {
        (va, true)
    }
}

/// `dst.len() / SECTOR` sectors from `lba` on.
fn read_sectors<D: BlockDevice>(dev: &mut D, lba: u32, dst: &mut [u8]) -> Result<(), FatError> {
    let n = dev.read_sectors(lba, dst);
    if n == dst.len() / SECTOR {
        Ok(())
    } else {
        Err(FatError::Io(lba + n as u32))
    }
}

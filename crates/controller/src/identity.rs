//! Durable issuance for one shadow-policy slot. A restart always recovers
//! unbound. Samples and advisory decisions deliberately never survive a writer.
use sha2::{Digest, Sha256};
use std::{
    fs::{self, File},
    os::unix::fs::{MetadataExt, OpenOptionsExt},
    path::Path,
};
use tomo_collector::shadow::{Binding, Decision, Guard, Invalid, Sample};
use tomo_journal::{Error, Journal, Result, Run};

const DEPLOYMENT: &str = "tomo.shadow.v1";
const SLOT: &str = "controller-slot";

pub struct DurableGuard {
    journal: Journal,
    run: Run,
    high: u64,
    current: Option<u64>,
    guard: Guard,
    failed: bool,
}

fn directory(path: &Path) -> Result<&Path> {
    let dir = path.parent().ok_or(Error::InvalidTransition)?;
    let meta = fs::symlink_metadata(dir).map_err(Error::Io)?;
    if !meta.is_dir() || meta.mode() & 0o077 != 0 {
        return Err(Error::InvalidTransition);
    }
    Ok(dir)
}

fn fingerprint(b: Binding) -> [u8; 32] {
    Sha256::new()
        .chain_update(b"tomo.binding.v1")
        .chain_update(b.worker.to_be_bytes())
        .chain_update(b.boot.to_be_bytes())
        .chain_update(b.machine.to_be_bytes())
        .chain_update(b.generation.to_be_bytes())
        .chain_update(b.cgroup.to_be_bytes())
        .chain_update(b.pid.to_be_bytes())
        .chain_update(b.pid_start_ticks.to_be_bytes())
        .chain_update(b.membership_epoch.to_be_bytes())
        .finalize()
        .into()
}

impl DurableGuard {
    /// Provision once in a private stable directory. Never use as a recovery fallback.
    pub fn create(path: &Path, slot: [u8; 32]) -> Result<Self> {
        let dir = directory(path)?;
        if slot == [0; 32] {
            return Err(Error::InvalidTransition);
        }
        File::options()
            .write(true)
            .create_new(true)
            .mode(0o600)
            .open(path)
            .map_err(Error::Io)?;
        let mut journal = Journal::open(path)?;
        let run = journal.begin_run(DEPLOYMENT, SLOT, &slot)?;
        journal.initialize_epochs(&run)?;
        File::open(dir)
            .and_then(|f| f.sync_all())
            .map_err(Error::Io)?;
        Ok(Self::unbound(journal, run, 0))
    }

    /// Reopen only this slot. A concurrent writer or missing state is fatal.
    pub fn recover(path: &Path, slot: [u8; 32]) -> Result<Self> {
        directory(path)?;
        let meta = fs::symlink_metadata(path).map_err(Error::Io)?;
        if !meta.is_file() || meta.nlink() != 1 || meta.mode() & 0o077 != 0 || slot == [0; 32] {
            return Err(Error::InvalidTransition);
        }
        let mut journal = Journal::open_existing(path)?;
        let run = journal.resume_run(DEPLOYMENT, SLOT, &slot)?;
        let high = journal.recover_epochs(&run)?;
        Ok(Self::unbound(journal, run, high))
    }

    fn unbound(journal: Journal, run: Run, high: u64) -> Self {
        Self {
            journal,
            run,
            high,
            current: None,
            guard: Guard::new(high),
            failed: false,
        }
    }

    pub fn high_water(&self) -> u64 {
        self.high
    }

    /// The trusted caller supplies a fresh observation digest. A receipt may
    /// never authorize another epoch, even for the same binding.
    pub fn bind(&mut self, binding: Binding, receipt: [u8; 32]) -> Result<u64> {
        if self.failed || self.current.is_some() || receipt == [0; 32] {
            return Err(Error::InvalidTransition);
        }
        // On uncertain commit do not issue again until reopened.
        self.failed = true;
        let epoch =
            match self
                .journal
                .issue_epoch(&self.run, self.high, &receipt, &fingerprint(binding))
            {
                Err(Error::Conflict) => {
                    self.failed = false;
                    return Err(Error::Conflict);
                }
                other => other?,
            };
        self.high = epoch;
        self.guard
            .bind(epoch, binding)
            .map_err(|_| Error::InvalidTransition)?;
        self.current = Some(epoch);
        self.failed = false;
        Ok(epoch)
    }

    /// Complete this before changing provider state. Discard all pending
    /// advice first, including when a sample fault already invalidated it.
    pub fn retire(&mut self, epoch: u64) -> Result<()> {
        if self.failed || self.current != Some(epoch) {
            return Err(Error::InvalidTransition);
        }
        self.current = None;
        self.guard = Guard::new(self.high);
        self.failed = true;
        self.journal.retire_epoch(&self.run, epoch)?;
        self.failed = false;
        Ok(())
    }

    pub fn observe(
        &mut self,
        epoch: u64,
        sample: Sample,
        remaining_us: u64,
        max_interval_us: u64,
    ) -> std::result::Result<(), Invalid> {
        self.guard
            .observe(epoch, sample, remaining_us, max_interval_us)
    }

    pub fn take(
        &mut self,
        epoch: u64,
        binding: Binding,
        seq: u64,
        now_us: u64,
    ) -> Option<Decision> {
        self.guard.take(epoch, binding, seq, now_us)
    }
}

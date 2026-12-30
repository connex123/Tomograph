//! Optional tables for a dedicated single-slot shadow controller journal.
//! The latest issuance may be open only for the writer that committed it.
use super::{Error, Journal, Result, Run};
use rusqlite::params;

impl Journal {
    pub fn initialize_epochs(&mut self, run: &Run) -> Result<()> {
        let tx = self.transaction(run)?;
        if run.generation != 1 {
            return Err(Error::InvalidTransition);
        }
        tx.execute_batch(
            "CREATE TABLE epoch_head(
                 run INTEGER PRIMARY KEY REFERENCES runs(id),
                 high INTEGER NOT NULL CHECK(high >= 0)
             ) STRICT;
             CREATE TABLE epoch_receipts(
                 run INTEGER NOT NULL REFERENCES epoch_head(run),
                 epoch INTEGER NOT NULL CHECK(epoch > 0),
                 writer INTEGER NOT NULL CHECK(writer > 0),
                 receipt BLOB NOT NULL CHECK(length(receipt)=32),
                 binding BLOB NOT NULL CHECK(length(binding)=32),
                 retired_by INTEGER CHECK(retired_by >= writer),
                 PRIMARY KEY(run,epoch), UNIQUE(run,receipt)
             ) STRICT, WITHOUT ROWID;
             CREATE UNIQUE INDEX one_open_epoch ON epoch_receipts(run) WHERE retired_by IS NULL;",
        )?;
        tx.execute("INSERT INTO epoch_head VALUES(?1,0)", [run.id])?;
        tx.commit()?;
        Ok(())
    }

    /// A new writer can recover the counter but never the old authority.
    pub fn recover_epochs(&mut self, run: &Run) -> Result<u64> {
        let tx = self.transaction(run)?;
        let high: i64 =
            tx.query_row("SELECT high FROM epoch_head WHERE run=?1", [run.id], |r| {
                r.get(0)
            })?;
        let (count, last, bad): (i64, i64, i64) = tx.query_row(
            "SELECT count(*),coalesce(max(epoch),0),
             count(*) FILTER (WHERE writer >= ?2 OR retired_by >= ?2
                 OR (retired_by IS NULL AND epoch <> ?3))
             FROM epoch_receipts WHERE run=?1",
            params![run.id, run.generation, high],
            |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
        )?;
        if high != count || high != last || bad != 0 {
            return Err(Error::InvalidTransition);
        }
        tx.execute(
            "UPDATE epoch_receipts SET retired_by=?2 WHERE run=?1 AND retired_by IS NULL",
            params![run.id, run.generation],
        )?;
        tx.commit()?;
        Ok(high as u64)
    }

    /// Commit the epoch and its unique observation receipt together before use.
    pub fn issue_epoch(
        &mut self,
        run: &Run,
        high: u64,
        receipt: &[u8; 32],
        binding: &[u8; 32],
    ) -> Result<u64> {
        let next = i64::try_from(high)
            .ok()
            .and_then(|n| n.checked_add(1))
            .ok_or(Error::InvalidTransition)?;
        let tx = self.transaction(run)?;
        if tx.execute(
            "UPDATE epoch_head SET high=?2 WHERE run=?1 AND high=?2-1",
            params![run.id, next],
        )? != 1
        {
            return Err(Error::InvalidTransition);
        }
        if tx.execute(
            "INSERT INTO epoch_receipts(run,epoch,writer,receipt,binding)
             VALUES(?1,?2,?3,?4,?5) ON CONFLICT DO NOTHING",
            params![run.id, next, run.generation, receipt, binding],
        )? != 1
        {
            return Err(Error::Conflict);
        }
        tx.commit()?;
        Ok(next as u64)
    }

    pub fn retire_epoch(&mut self, run: &Run, epoch: u64) -> Result<()> {
        let tx = self.transaction(run)?;
        if tx.execute(
            "UPDATE epoch_receipts SET retired_by=?3
             WHERE run=?1 AND epoch=?2 AND writer=?3 AND retired_by IS NULL",
            params![run.id, epoch, run.generation],
        )? != 1
        {
            return Err(Error::InvalidTransition);
        }
        tx.commit()?;
        Ok(())
    }
}

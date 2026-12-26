//! Native driver records use their own run-scoped sequence, independent of
//! command outbox events. Payloads stay opaque so the driver owns wire decoding.
use super::{Error, Journal, Result, Run};
use rusqlite::params;

const MAX_RECORD: usize = 16 * 1024;
const MAX_EVENTS: i64 = 1024;

impl Journal {
    /// Append exactly the next record, returning only after a FULL WAL commit.
    /// Even byte-identical repeated sequence numbers are rejected.
    pub fn append_native(&mut self, run: &Run, seq: i64, record: &[u8]) -> Result<()> {
        let tx = self.transaction(run)?;
        if !(1..=MAX_EVENTS).contains(&seq) || !(1..=MAX_RECORD).contains(&record.len()) {
            return Err(Error::InvalidTransition);
        }
        // With positive unique sequence numbers, count == max proves the
        // entire prefix exists. A missing interior event must block appends.
        let (count, last, generation): (i64, i64, i64) = tx.query_row(
            "SELECT count(*),coalesce(max(seq),0),coalesce(max(generation),0)
             FROM native_events WHERE run=?1",
            [run.id],
            |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
        )?;
        if count != seq - 1 || last != count || generation > run.generation {
            return Err(Error::InvalidTransition);
        }
        let inserted = tx.execute(
            "INSERT INTO native_events(run,seq,generation,record) VALUES (?1,?2,?3,?4)",
            params![run.id, seq, run.generation, record],
        )?;
        if inserted != 1 {
            return Err(Error::InvalidTransition);
        }
        tx.commit()?;
        Ok(())
    }

    /// Read the full history, including superseded generations, through the
    /// current handle only. Reject gaps and inconsistent metadata atomically.
    pub fn native_events(&self, run: &Run) -> Result<Vec<Vec<u8>>> {
        self.read_native(run, run.generation, None)
    }

    /// Check an initial writer's evidence before its first recovery mutation.
    /// A refused inspection may have advanced the handle without emitting rows.
    pub fn initial_native_events(&self, run: &Run) -> Result<Vec<Vec<u8>>> {
        self.read_native(run, 1, None)
    }

    /// Read exactly the closed prefix from previous writers. The driver
    /// specifies the generation of every record, including observations.
    pub fn native_events_for_generations(
        &self,
        run: &Run,
        expected: &[i64],
    ) -> Result<Vec<Vec<u8>>> {
        if expected.is_empty() || expected.len() > MAX_EVENTS as usize {
            return Err(Error::InvalidTransition);
        }
        self.read_native(run, run.generation - 1, Some(expected))
    }

    fn read_native(
        &self,
        run: &Run,
        latest: i64,
        expected: Option<&[i64]>,
    ) -> Result<Vec<Vec<u8>>> {
        let tx = self.transaction(run)?;
        let mut query = tx
            .prepare("SELECT seq,generation,record FROM native_events WHERE run=?1 ORDER BY seq")?;
        let mut rows = query.query([run.id])?;
        let mut records = Vec::new();
        let mut previous = 1;
        while let Some(row) = rows.next()? {
            let seq: i64 = row.get(0)?;
            let generation: i64 = row.get(1)?;
            let bytes = row
                .get_ref(2)?
                .as_blob()
                .map_err(|_| Error::InvalidTransition)?;
            if seq != records.len() as i64 + 1
                || seq > MAX_EVENTS
                || !(previous..=latest).contains(&generation)
                || expected.is_some_and(|plan| plan.get(records.len()) != Some(&generation))
                || !(1..=MAX_RECORD).contains(&bytes.len())
            {
                return Err(Error::InvalidTransition);
            }
            records.push(bytes.to_vec());
            previous = generation;
        }
        if expected.is_some_and(|plan| plan.len() != records.len()) {
            return Err(Error::InvalidTransition);
        }
        Ok(records)
    }
}

//! Local, single-writer command journal. A dispatching command without a reply
//! has an unknown external outcome. Only reconciliation can resolve it.
//! Request digests must cover canonical semantic inputs, excluding retry metadata.
#[cfg(feature = "fault-drills")]
mod faults;
mod local;
pub use local::verify_local;
mod native;
pub mod recovery;

use rusqlite::{Connection, OptionalExtension, Transaction, params};
use std::{fs::File, path::Path, sync::Arc};

#[derive(Debug)]
pub enum Error {
    Io(std::io::Error),
    Sql(rusqlite::Error),
    Schema(i64),
    WalUnavailable,
    Conflict,
    StaleGeneration,
    InvalidTransition,
}
impl Error {
    /// True only when SQLite reported SQLITE_FULL.
    pub fn is_disk_full(&self) -> bool {
        matches!(self, Self::Sql(e) if e.sqlite_error_code() == Some(rusqlite::ErrorCode::DiskFull))
    }
}

impl From<rusqlite::Error> for Error {
    fn from(e: rusqlite::Error) -> Self {
        Self::Sql(e)
    }
}
impl std::fmt::Display for Error {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "journal: {self:?}")
    }
}
impl std::error::Error for Error {}
pub type Result<T> = std::result::Result<T, Error>;

// A concurrent fork can retain a duplicate descriptor until exec. Release
// the flock explicitly after the SQLite connection closes, even in that gap.
struct WriterLock(File);
impl Drop for WriterLock {
    fn drop(&mut self) {
        let _ = fs2::FileExt::unlock(&self.0);
    }
}

pub struct Journal {
    db: Connection,
    _lock: WriterLock,
    session: Arc<()>,
}
#[derive(Debug)]
pub struct Run {
    session: Arc<()>,
    id: i64,
    generation: i64,
}
impl Run {
    pub fn generation(&self) -> i64 {
        self.generation
    }
}
#[derive(Debug, PartialEq, Eq)]
pub struct Command {
    pub id: i64,
    pub state: String,
    pub reply: Option<Vec<u8>>,
}
#[derive(Debug, PartialEq, Eq)]
pub struct Event {
    pub seq: i64,
    pub operation: i64,
    pub generation: i64,
    pub kind: String,
    pub request: String,
}

impl Journal {
    /// Requires a durable local file and an exclusive fs2 advisory lock.
    pub fn open(path: impl AsRef<Path>) -> Result<Self> {
        let path = path.as_ref();
        let lock = File::options()
            .read(true)
            .write(true)
            .create(true)
            .truncate(false)
            .open(path)
            .map_err(Error::Io)?;
        fs2::FileExt::try_lock_exclusive(&lock).map_err(Error::Io)?;
        let db = Connection::open(path)?;
        let version = db.query_row("PRAGMA user_version", [], |row| row.get::<_, i64>(0))?;
        if !(0..=3).contains(&version) {
            return Err(Error::Schema(version));
        }
        let mode: String = db.query_row("PRAGMA journal_mode=WAL", [], |row| row.get(0))?;
        if mode != "wal" {
            return Err(Error::WalUnavailable);
        }
        db.execute_batch("PRAGMA foreign_keys=ON; PRAGMA synchronous=FULL;")?;
        if version == 0 {
            db.execute_batch(include_str!("schema.sql"))?;
        }
        if version < 2 {
            db.execute_batch(include_str!("effects.sql"))?;
        }
        if version < 3 {
            db.execute_batch(include_str!("native.sql"))?;
        }
        Ok(Self {
            db,
            _lock: WriterLock(lock),
            session: Arc::new(()),
        })
    }

    /// Each acquisition supersedes previous handles for the deployment and run.
    pub fn begin_run(&mut self, deployment: &str, name: &str, policy: &[u8; 32]) -> Result<Run> {
        self.db
            .query_row(
                "INSERT INTO runs(deployment,name,policy,generation) VALUES (?1,?2,?3,1)
             ON CONFLICT(deployment,name) DO UPDATE SET generation=generation+1
             WHERE policy=excluded.policy RETURNING id,generation",
                params![deployment, name, policy],
                |r| {
                    Ok(Run {
                        session: self.session.clone(),
                        id: r.get(0)?,
                        generation: r.get(1)?,
                    })
                },
            )
            .optional()?
            .ok_or(Error::Conflict)
    }

    fn transaction(&self, run: &Run) -> Result<Transaction<'_>> {
        if !Arc::ptr_eq(&self.session, &run.session) {
            return Err(Error::StaleGeneration);
        }
        // Read-only exports and mutations must both validate the current
        // generation inside the same snapshot as the operation.
        let tx = self.db.unchecked_transaction()?;
        if !tx
            .prepare("SELECT 1 FROM runs WHERE id=?1 AND generation=?2")?
            .exists(params![run.id, run.generation])?
        {
            return Err(Error::StaleGeneration);
        }
        Ok(tx)
    }

    /// Read an existing command under the current generation. Unlike submit,
    /// a missing request or mismatched digest fails without emitting an intent.
    pub fn lookup(&self, run: &Run, request: &str, digest: &[u8; 32]) -> Result<Command> {
        let tx = self.transaction(run)?;
        read_command(&tx, run, request, digest)
    }

    pub fn submit(&mut self, run: &Run, request: &str, digest: &[u8; 32]) -> Result<Command> {
        if request.starts_with(recovery::PREFIX) {
            return Err(Error::Conflict);
        }
        let tx = self.transaction(run)?;
        let inserted = tx.execute(
            "INSERT INTO commands(run,request,digest,state) VALUES (?1,?2,?3,'pending')
             ON CONFLICT(run,request) DO NOTHING",
            params![run.id, request, digest],
        )?;
        let command = read_command(&tx, run, request, digest)?;
        if inserted == 1 {
            emit(&tx, run, command.id, "intent")?;
        }
        tx.commit()?;
        Ok(command)
    }

    /// Commits the dispatch marker before invoking the provider, outside SQLite.
    pub fn dispatch<T>(
        &mut self,
        run: &Run,
        operation: i64,
        call: impl FnOnce() -> T,
    ) -> Result<T> {
        let tx = self.transaction(run)?;
        if tx.execute(
            "UPDATE commands SET state='dispatching'
                       WHERE run=?1 AND id=?2 AND state='pending'
                       AND NOT EXISTS (SELECT 1 FROM effects WHERE operation=?2)",
            params![run.id, operation],
        )? != 1
        {
            return Err(Error::InvalidTransition);
        }
        emit(&tx, run, operation, "dispatch")?;
        tx.commit()?;
        Ok(call())
    }

    pub fn complete(&mut self, run: &Run, operation: i64, reply: &[u8]) -> Result<()> {
        let tx = self.transaction(run)?;
        if tx.execute(
            "UPDATE commands SET state='completed',reply=?3
                       WHERE run=?1 AND id=?2 AND state='dispatching'
                       AND NOT EXISTS (SELECT 1 FROM effects WHERE operation=?2)",
            params![run.id, operation, reply],
        )? != 1
        {
            return Err(Error::InvalidTransition);
        }
        emit(&tx, run, operation, "completed")?;
        tx.commit()?;
        Ok(())
    }

    /// Cursor is exclusive and scoped to a run. Advance only after durable export.
    pub fn events_after(&self, run: &Run, cursor: i64) -> Result<Vec<Event>> {
        let tx = self.transaction(run)?;
        let mut query = tx.prepare(
            "SELECT e.seq,e.operation,e.generation,e.kind,c.request FROM outbox e
             JOIN commands c ON e.run=c.run AND e.operation=c.id
             WHERE e.run=?1 AND e.seq>?2 ORDER BY e.seq",
        )?;
        Ok(query
            .query_map(params![run.id, cursor], |r| {
                Ok(Event {
                    seq: r.get(0)?,
                    operation: r.get(1)?,
                    generation: r.get(2)?,
                    kind: r.get(3)?,
                    request: r.get(4)?,
                })
            })?
            .collect::<rusqlite::Result<_>>()?)
    }
}

fn read_command(
    tx: &Transaction<'_>,
    run: &Run,
    request: &str,
    digest: &[u8; 32],
) -> Result<Command> {
    tx.query_row(
        "SELECT id,state,reply FROM commands WHERE run=?1 AND request=?2 AND digest=?3",
        params![run.id, request, digest],
        |r| {
            Ok(Command {
                id: r.get(0)?,
                state: r.get(1)?,
                reply: r.get(2)?,
            })
        },
    )
    .optional()?
    .ok_or(Error::Conflict)
}

fn emit(tx: &Transaction<'_>, run: &Run, op: i64, kind: &str) -> Result<()> {
    tx.execute(
        "INSERT INTO outbox(run,seq,operation,generation,kind)
         SELECT ?1,coalesce(max(seq),0)+1,?2,?3,?4 FROM outbox WHERE run=?1",
        params![run.id, op, run.generation, kind],
    )?;
    Ok(())
}

#[cfg(test)]
mod tests;

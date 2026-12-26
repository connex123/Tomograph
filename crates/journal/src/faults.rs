//! Connection-local drills for disposable native journals.
use super::{Error, Journal, Result};
use crate::Run;
use rusqlite::{OptionalExtension, params};

impl Journal {
    /// Inject a real SQLite page allocation failure into the next completion
    /// of a dispatched native restore. The main database cap applies to the
    /// entire connection. Drop the journal after this drill, even on error.
    pub fn arm_completion_full(&mut self, run: &Run, operation: i64) -> Result<()> {
        let tx = self.transaction(run)?;
        let request: String = tx
            .query_row(
                "SELECT c.request FROM commands c JOIN outbox e
             ON c.run=e.run AND c.id=e.operation
             WHERE c.run=?1 AND c.id=?2 AND c.state='dispatching'
               AND c.reply IS NULL AND e.kind='dispatch' AND e.generation=?3
               AND NOT EXISTS (SELECT 1 FROM effects WHERE operation=c.id)",
                params![run.id, operation, run.generation],
                |row| row.get(0),
            )
            .optional()?
            .ok_or(Error::InvalidTransition)?;
        let seq = request
            .strip_prefix("native/")
            .and_then(|v| v.strip_suffix("/restore"))
            .and_then(|v| v.parse::<usize>().ok())
            .ok_or(Error::InvalidTransition)?;
        if !(1..=1024).contains(&seq) || request != format!("native/{seq}/restore") {
            return Err(Error::InvalidTransition);
        }

        // By AFTER INSERT both the normal reply and its completion event
        // are staged. A free page reserve could allow the allocation to
        // succeed, so abort in that case too, with a distinct error code.
        tx.execute_batch(&format!(
            "CREATE TEMP TRIGGER drill_completion_full AFTER INSERT ON main.outbox
             WHEN NEW.run={} AND NEW.operation={operation} AND NEW.kind='completed'
             BEGIN
               UPDATE commands SET reply=zeroblob(1048576) WHERE id=NEW.operation;
               SELECT RAISE(ABORT, 'fault drill unexpectedly allocated pages');
             END;",
            run.id
        ))?;
        let pages: i64 = tx.query_row("PRAGMA main.page_count", [], |row| row.get(0))?;
        let cap: i64 = tx.query_row(&format!("PRAGMA main.max_page_count={pages}"), [], |row| {
            row.get(0)
        })?;
        if pages <= 0 || cap != pages {
            return Err(Error::InvalidTransition);
        }
        tx.commit()?;
        Ok(())
    }
}

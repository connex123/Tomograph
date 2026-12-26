//! Read-only replay of a finished local controller experiment.
use super::{Error, Result};
use rusqlite::{Connection, OpenFlags, params};
use std::{
    fs::{self, File, Metadata},
    os::unix::{ffi::OsStrExt, fs::MetadataExt},
    path::Path,
};

fn require(ok: bool) -> Result<()> {
    if ok { Ok(()) } else { Err(Error::Conflict) }
}

fn closed(path: &Path) -> Result<Metadata> {
    let meta = fs::symlink_metadata(path).map_err(Error::Io)?;
    require(meta.is_file() && meta.nlink() == 1 && (1..=16 * 1024 * 1024).contains(&meta.len()))?;
    // Immutable reads ignore rollback journals and WAL frames. Never use
    // that mode to interpret incomplete or potentially active evidence.
    for suffix in ["-journal", "-wal", "-shm"] {
        let mut sidecar = path.as_os_str().to_owned();
        sidecar.push(suffix);
        match fs::symlink_metadata(sidecar) {
            Err(err) if err.kind() == std::io::ErrorKind::NotFound => (),
            Err(err) => return Err(Error::Io(err)),
            Ok(_) => return Err(Error::Conflict),
        }
    }
    Ok(meta)
}

fn same(a: &Metadata, b: &Metadata) -> bool {
    a.dev() == b.dev()
        && a.ino() == b.ino()
        && a.len() == b.len()
        && a.ctime() == b.ctime()
        && a.ctime_nsec() == b.ctime_nsec()
        && a.mtime() == b.mtime()
        && a.mtime_nsec() == b.mtime_nsec()
}

fn read_only(path: &Path) -> Result<Connection> {
    use std::fmt::Write;
    // Escape literal URI delimiters and non-UTF8 bytes in the caller's path.
    let mut uri = String::from("file:");
    for &b in std::path::absolute(path)
        .map_err(Error::Io)?
        .as_os_str()
        .as_bytes()
    {
        if b == b'/' || b.is_ascii_alphanumeric() {
            uri.push(char::from(b));
        } else {
            write!(uri, "%{b:02X}").unwrap();
        }
    }
    uri.push_str("?mode=ro&immutable=1");
    let flags = OpenFlags::SQLITE_OPEN_READ_ONLY
        | OpenFlags::SQLITE_OPEN_URI
        | OpenFlags::SQLITE_OPEN_NOFOLLOW;
    let db = Connection::open_with_flags(uri, flags)?;
    db.execute_batch("PRAGMA trusted_schema=OFF; PRAGMA query_only=ON; PRAGMA temp_store=MEMORY;")?;
    Ok(db)
}

fn schema(db: &Connection) -> Result<Vec<(String, String, Option<String>)>> {
    let mut stmt =
        db.prepare("SELECT type,name,sql FROM sqlite_schema ORDER BY type,name LIMIT 32")?;
    Ok(stmt
        .query_map([], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)))?
        .collect::<rusqlite::Result<_>>()?)
}

fn check_schema(db: &Connection) -> Result<()> {
    let version = db.query_row("PRAGMA user_version", [], |r| r.get::<_, i64>(0))?;
    if version != 3 {
        return Err(Error::Schema(version));
    }
    // Reject extra objects and substituted tables/views before evaluating
    // any application rows. Build the reference entirely in memory.
    let reference = Connection::open_in_memory()?;
    for migration in [
        include_str!("schema.sql"),
        include_str!("effects.sql"),
        include_str!("native.sql"),
    ] {
        reference.execute_batch(migration)?;
    }
    require(schema(db)? == schema(&reference)?)?;
    require(db.query_row("PRAGMA integrity_check(1)", [], |r| r.get::<_, String>(0))? == "ok")?;
    require(!db.prepare("PRAGMA foreign_key_check")?.exists([])?)
}

/// Check one closed local journal against the three expected jobs in dispatch
/// order. This never opens a writer, migrates the file, or acquires a new run.
pub fn verify_local(
    path: &Path,
    profile: &str,
    policy: &[u8; 32],
    commands: &[(&str, [u8; 32], Vec<u8>)],
) -> Result<()> {
    require(commands.len() == 3)?;
    let before = closed(path)?;
    let file = File::open(path).map_err(Error::Io)?;
    fs2::FileExt::try_lock_shared(&file).map_err(Error::Io)?;
    require(same(&before, &file.metadata().map_err(Error::Io)?))?;
    let db = read_only(path)?;
    check_schema(&db)?;
    require(db.query_row(
        "SELECT (SELECT count(*) FROM runs)=1
          AND EXISTS(SELECT 1 FROM runs WHERE id=1 AND deployment='local'
                     AND name=?1 AND policy=?2 AND generation=1)
          AND (SELECT count(*) FROM commands)=3
          AND (SELECT count(*) FROM outbox)=9
          AND NOT EXISTS(SELECT 1 FROM effects)
          AND NOT EXISTS(SELECT 1 FROM observed_ids)
          AND NOT EXISTS(SELECT 1 FROM native_events)",
        params![profile, policy],
        |r| r.get::<_, bool>(0),
    )?)?;
    let mut cmd = db.prepare(
        "SELECT 1 FROM commands WHERE id=?1 AND run=1 AND request=?2
          AND digest=?3 AND state='completed' AND reply=?4",
    )?;
    let mut event = db.prepare(
        "SELECT 1 FROM outbox WHERE run=1 AND seq=?1 AND operation=?2 AND generation=1 AND kind=?3",
    )?;
    for (index, (name, digest, reply)) in commands.iter().enumerate() {
        let id = index as i64 + 1;
        require(cmd.exists(params![id, name, digest, reply])?)?;
        for (offset, kind) in ["intent", "dispatch", "completed"].iter().enumerate() {
            let seq = index * 3 + offset + 1;
            require(event.exists(params![seq, id, kind])?)?;
        }
    }
    require(same(&before, &closed(path)?))
}

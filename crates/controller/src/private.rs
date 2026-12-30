use std::{
    fs::{self, File},
    os::unix::fs::{MetadataExt, OpenOptionsExt},
    path::Path,
};
use tomo_journal::{Error, Journal, Result};

fn directory(path: &Path) -> Result<&Path> {
    let dir = path.parent().ok_or(Error::InvalidTransition)?;
    let meta = fs::symlink_metadata(dir).map_err(Error::Io)?;
    if !meta.is_dir() || meta.mode() & 0o077 != 0 {
        return Err(Error::InvalidTransition);
    }
    Ok(dir)
}

pub fn create(path: &Path) -> Result<Journal> {
    directory(path)?;
    File::options()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(path)
        .map_err(Error::Io)?;
    Journal::open(path)
}

pub fn sync_parent(path: &Path) -> Result<()> {
    File::open(directory(path)?)
        .and_then(|f| f.sync_all())
        .map_err(Error::Io)
}

pub fn recover(path: &Path) -> Result<Journal> {
    directory(path)?;
    let meta = fs::symlink_metadata(path).map_err(Error::Io)?;
    if !meta.is_file() || meta.nlink() != 1 || meta.mode() & 0o077 != 0 {
        return Err(Error::InvalidTransition);
    }
    Journal::open_existing(path)
}

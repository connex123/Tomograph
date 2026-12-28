//! Only local, private run directories are supported. Retain the exact descriptor
//! that supplied the evidence, including while checking the live inventory.
use std::{
    fs::{File, OpenOptions},
    io::{Read, Seek},
    os::unix::fs::{MetadataExt, OpenOptionsExt},
    path::{Path, PathBuf},
};

pub(super) struct Receipts {
    file: File,
    path: PathBuf,
    pub text: String,
}

impl Receipts {
    pub fn open(limit: u64) -> Result<Self, String> {
        Self::at(Path::new("lab.jsonl"), limit)
    }

    pub(super) fn at(path: &Path, limit: u64) -> Result<Self, String> {
        let expected = path.symlink_metadata().map_err(|_| "missing receipt log")?;
        if !expected.is_file() || expected.nlink() != 1 || expected.len() > limit {
            return Err("expected bounded, single-link receipt log".into());
        }
        let mut file = OpenOptions::new()
            .read(true)
            .append(true)
            .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK | libc::O_NOCTTY)
            .open(path)
            .map_err(|_| "receipt log unavailable")?;
        let meta = file
            .metadata()
            .map_err(|_| "receipt metadata unavailable")?;
        if meta.dev() != expected.dev()
            || meta.ino() != expected.ino()
            || !meta.is_file()
            || meta.nlink() != 1
        {
            return Err("receipt file changed during open".into());
        }
        let mut text = String::new();
        (&mut file)
            .take(limit + 1)
            .read_to_string(&mut text)
            .map_err(|_| "cannot read receipt log")?;
        if text.len() as u64 != expected.len() || text.len() as u64 > limit {
            return Err("receipt size changed during read".into());
        }
        Ok(Self {
            file,
            path: path.into(),
            text,
        })
    }

    fn recheck(&mut self) -> Result<(), String> {
        let meta = self
            .file
            .metadata()
            .map_err(|_| "receipt metadata unavailable")?;
        let path = self
            .path
            .symlink_metadata()
            .map_err(|_| "missing receipt log")?;
        if meta.nlink() != 1
            || path.dev() != meta.dev()
            || path.ino() != meta.ino()
            || meta.len() != self.text.len() as u64
        {
            return Err("receipt log changed during inspection".into());
        }
        self.file
            .rewind()
            .map_err(|_| "cannot rewind receipt log")?;
        let mut check = Vec::new();
        (&mut self.file)
            .take(meta.len() + 1)
            .read_to_end(&mut check)
            .map_err(|_| "cannot recheck receipt log")?;
        if check != self.text.as_bytes() {
            return Err("receipt log changed during inspection".into());
        }
        Ok(())
    }

    pub(super) fn sync_verified_prefix(&mut self) -> Result<(), String> {
        self.recheck()?;
        self.file
            .sync_all()
            .map_err(|_| "cannot sync receipt prefix")?;
        self.recheck()
    }

    pub fn into_journal(mut self) -> Result<File, String> {
        self.recheck()?;
        Ok(self.file)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{fs, io::Write, os::unix::fs::symlink};

    #[test]
    fn prefix_sync_requires_original_bytes_and_descriptor() {
        let dir = std::env::temp_dir().join(format!("tomo-sync-{}", std::process::id()));
        fs::create_dir(&dir).unwrap();
        let path = dir.join("log");
        fs::write(&path, b"scan\n").unwrap();
        let mut edited = Receipts::at(&path, 5).unwrap();
        fs::write(&path, b"edit\n").unwrap();
        assert!(edited.sync_verified_prefix().is_err());
        let mut swapped = Receipts::at(&path, 5).unwrap();
        fs::rename(&path, dir.join("old")).unwrap();
        fs::write(&path, b"edit\n").unwrap();
        assert!(swapped.sync_verified_prefix().is_err());
        let mut valid = Receipts::at(&path, 5).unwrap();
        valid.sync_verified_prefix().unwrap();
        valid.sync_verified_prefix().unwrap();
        assert_eq!(fs::read(&path).unwrap(), b"edit\n");
        // A successful sync does not authorize a later change during inventory.
        fs::write(&path, b"scan\n").unwrap();
        assert!(valid.into_journal().is_err());
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn reject_link_oversize_and_swapped_or_modified_journal() {
        let dir = std::env::temp_dir().join(format!("tomo-receipt-{}", std::process::id()));
        fs::create_dir(&dir).unwrap();
        let path = dir.join("log");
        let other = dir.join("alias");
        fs::write(&path, "seen").unwrap();
        let read = || Receipts::at(&path, 4);
        assert!(Receipts::at(&path, 3).is_err());
        assert!(Receipts::at(&dir, 4).is_err());
        symlink(&path, &other).unwrap();
        assert!(Receipts::at(&other, 4).is_err());
        fs::remove_file(&other).unwrap();
        fs::hard_link(&path, &other).unwrap();
        assert!(read().is_err());
        fs::remove_file(&other).unwrap();
        let original = read().unwrap();
        fs::rename(&path, &other).unwrap();
        fs::write(&path, "seen").unwrap();
        assert!(original.into_journal().is_err());
        let changed = read().unwrap();
        fs::write(&path, "edit").unwrap();
        assert!(changed.into_journal().is_err());
        let mut valid = read().unwrap().into_journal().unwrap();
        valid.write_all(b" ok").unwrap();
        assert_eq!(fs::read(&path).unwrap(), b"edit ok");
        assert_eq!(fs::read(&other).unwrap(), b"seen");
        fs::remove_dir_all(dir).unwrap();
    }
}

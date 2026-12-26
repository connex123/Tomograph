//! Read three fixed paths from a quiescent, trusted inspector attachment.
//! The CLI only accepts whole virtio block devices. Never mount or execute input.
use ext4_view::{Ext4, Ext4Read, FileType};
use serde::Serialize;
use std::{
    cell::Cell,
    error::Error,
    fs::{self, File, OpenOptions},
    os::unix::fs::{FileExt, FileTypeExt, MetadataExt, OpenOptionsExt},
    path::Path,
    process::ExitCode,
    rc::Rc,
};

type Result<T> = std::result::Result<T, &'static str>;
const MIB: u64 = 1024 * 1024;
const LIMIT: u64 = 16 * MIB;
const MAX_SIZE: u64 = 10 * 1024 * MIB;

#[derive(Serialize, Debug)]
struct Report {
    marker: String,
    source: String,
    test: String,
    bytes_read: u64,
    needs_recovery: bool,
}

struct Reader {
    file: File,
    size: u64,
    count: Rc<Cell<u64>>,
}

impl Ext4Read for Reader {
    fn read(
        &mut self,
        offset: u64,
        buf: &mut [u8],
    ) -> std::result::Result<(), Box<dyn Error + Send + Sync>> {
        let len = buf.len() as u64;
        if offset > self.size || len > self.size - offset || len > LIMIT - self.count.get() {
            return Err("read limit".into());
        }
        self.count.set(self.count.get() + len);
        self.file.read_exact_at(buf, offset)?;
        Ok(())
    }
}

fn device_name(path: &str, slot: &str, size: u64) -> Result<()> {
    if !matches!(
        path.as_bytes(),
        [b'/', b'd', b'e', b'v', b'/', b'v', b'd', b'a'..=b'z']
    ) || !matches!(slot, "left" | "right")
        || !(32 * MIB..=MAX_SIZE).contains(&size)
        || size % 512 != 0
    {
        return Err("arguments");
    }
    Ok(())
}

fn check_sysfs(sys: &Path, slot: &str, size: u64, number: &str, mounts: &str) -> Result<()> {
    for (key, value) in [
        ("serial", slot),
        ("dev", number),
        ("size", &(size / 512).to_string()),
    ] {
        let raw = fs::read_to_string(sys.join(key)).map_err(|_| "identity")?;
        if raw.strip_suffix('\n').unwrap_or(&raw) != value {
            return Err("identity");
        }
    }
    // Reject all partitions, even when only the whole disk was requested.
    for entry in fs::read_dir(sys).map_err(|_| "partitions")? {
        if entry
            .map_err(|_| "partitions")?
            .file_name()
            .as_encoded_bytes()
            .starts_with(b"vd")
        {
            return Err("partitions");
        }
    }
    if fs::read_dir(sys.join("holders"))
        .map_err(|_| "holders")?
        .next()
        .is_some()
    {
        return Err("holders");
    }
    if mounts.is_empty()
        || mounts
            .lines()
            .any(|line| line.split_whitespace().nth(2).is_none_or(|v| v == number))
    {
        return Err("mounted");
    }
    Ok(())
}

fn device(path: &str, slot: &str, size: u64) -> Result<File> {
    device_name(path, slot, size)?;
    let before = fs::symlink_metadata(path).map_err(|_| "device")?;
    if !before.file_type().is_block_device() {
        return Err("device");
    }
    let number = format!(
        "{}:{}",
        libc::major(before.rdev()),
        libc::minor(before.rdev())
    );
    let sys = Path::new("/sys/block").join(&path[5..]);
    let check = || {
        let mounts = fs::read_to_string("/proc/self/mountinfo").map_err(|_| "mounted")?;
        check_sysfs(&sys, slot, size, &number, &mounts)
    };
    check()?;
    // Linux exclusive block opens reject devices held by mounts or swap,
    // including mounts outside the inspector's own namespace.
    let file = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_EXCL | libc::O_NONBLOCK)
        .open(path)
        .map_err(|_| "exclusive")?;
    let after = file.metadata().map_err(|_| "device")?;
    if !after.file_type().is_block_device()
        || before.rdev() != after.rdev()
        || before.dev() != after.dev()
        || before.ino() != after.ino()
    {
        return Err("identity");
    }
    check()?;
    Ok(file)
}

fn fixture(fs: &Ext4, path: &str) -> Result<String> {
    // Each path is a single fixed root child. Never resolve an intermediate link.
    let meta = fs.symlink_metadata(path).map_err(|_| "lookup")?;
    if meta.file_type() != FileType::Regular || meta.mode() != 0o644 || meta.len() > 512 {
        return Err("metadata");
    }
    let bytes = fs.read(path).map_err(|_| "content")?;
    if bytes.len() as u64 != meta.len() {
        return Err("content");
    }
    String::from_utf8(bytes).map_err(|_| "encoding")
}

fn scan(file: File, size: u64) -> Result<Report> {
    let count = Rc::new(Cell::new(0));
    let mut reader = Reader {
        file,
        size,
        count: count.clone(),
    };
    let mut sb = [0u8; 1024];
    reader.read(1024, &mut sb).map_err(|_| "superblock")?;
    let word = |i: usize| u32::from_le_bytes([sb[i], sb[i + 1], sb[i + 2], sb[i + 3]]);
    let log = word(24);
    let blocks = u64::from(word(4));
    let flags = word(96);
    let needs_recovery = flags & 4 != 0;
    if size > MAX_SIZE
        || sb[56..58] != [0x53, 0xef]
        || flags & 0x40 == 0
        || log > 2
        || blocks == 0
        || word(336) != 0
        || blocks * (1024 << log) > size
        || word(32) < 1024
        || word(40) == 0
        || word(232) != 0
        || (needs_recovery && (word(92) & 4 == 0 || word(224) == 0 || word(228) != 0))
    {
        return Err("geometry");
    }
    // Ext4::load overlays supported committed journal transactions in memory.
    // Unsupported journals fail closed. Never clear the recovery bit.
    let fs = Ext4::load(Box::new(reader)).map_err(|_| {
        if needs_recovery {
            "journal"
        } else {
            "filesystem"
        }
    })?;
    Ok(Report {
        marker: fixture(&fs, "/tomo-fixture")?,
        source: fixture(&fs, "/solution.py")?,
        test: fixture(&fs, "/test_solution.py")?,
        bytes_read: count.get(),
        needs_recovery,
    })
}

fn run() -> Result<String> {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    let [path, slot, size] = args.as_slice() else {
        return Err("arguments");
    };
    let size = size
        .to_str()
        .ok_or("arguments")?
        .parse::<u64>()
        .map_err(|_| "arguments")?;
    let file = device(
        path.to_str().ok_or("arguments")?,
        slot.to_str().ok_or("arguments")?,
        size,
    )?;
    serde_json::to_string(&scan(file, size)?).map_err(|_| "output")
}

fn main() -> ExitCode {
    std::panic::set_hook(Box::new(|_| {}));
    match std::panic::catch_unwind(run).unwrap_or(Err("filesystem")) {
        Ok(report) => {
            println!("{report}");
            ExitCode::SUCCESS
        }
        Err(category) => {
            eprintln!("blocked {category}");
            ExitCode::FAILURE
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{
        os::unix::fs::{PermissionsExt, symlink},
        path::PathBuf,
        process::Command,
    };

    struct Temp(PathBuf);
    impl Temp {
        fn new(label: &str) -> Self {
            let path =
                std::env::temp_dir().join(format!("tomo-scan-{}-{label}", std::process::id()));
            fs::create_dir(&path).unwrap();
            Self(path)
        }
    }
    impl Drop for Temp {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn strict_device_identity() {
        device_name("/dev/vda", "left", MAX_SIZE).unwrap();
        for path in ["/dev/vda1", "/tmp/vda", "/dev/vd.", "/dev/vda/", "/dev/sda"] {
            assert!(device_name(path, "left", MAX_SIZE).is_err());
        }
        assert!(device_name("/dev/vda", "boot", MAX_SIZE).is_err());
        assert!(device_name("/dev/vda", "left", MAX_SIZE + 512).is_err());
        assert!(device_name("/dev/vda", "left", 32 * MIB - 512).is_err());
        let tmp = Temp::new("sysfs");
        let root = &tmp.0;
        fs::create_dir(root.join("holders")).unwrap();
        for (key, value) in [
            ("serial", "right\n"),
            ("dev", "254:16\n"),
            ("size", "65536\n"),
        ] {
            fs::write(root.join(key), value).unwrap();
        }
        let valid = "3 2 254:0 / / rw - ext4 /dev/root rw\n";
        let inspect = |mounts: &str| check_sysfs(root, "right", 32 * MIB, "254:16", mounts);
        inspect(valid).unwrap();
        assert!(check_sysfs(root, "left", 32 * MIB, "254:16", valid).is_err());
        assert!(check_sysfs(root, "right", 64 * MIB, "254:16", valid).is_err());
        assert!(check_sysfs(root, "right", 32 * MIB, "254:32", valid).is_err());
        assert_eq!(
            inspect("3 2 254:16 / /x rw - ext4 /dev/alias rw"),
            Err("mounted")
        );
        fs::create_dir(root.join("holders/dm-1")).unwrap();
        assert_eq!(inspect(valid), Err("holders"));
        fs::create_dir(root.join("vdb1")).unwrap();
        assert_eq!(inspect(valid), Err("partitions"));
    }

    #[test]
    fn bounds_before_io() {
        let tmp = Temp::new("bounds");
        let path = tmp.0.join("short");
        fs::write(&path, [0u8; 2048]).unwrap();
        let mut reader = Reader {
            file: File::open(&path).unwrap(),
            size: 2048,
            count: Rc::new(Cell::new(LIMIT - 1)),
        };
        assert!(reader.read(0, &mut [0; 2]).is_err());
        assert!(reader.read(u64::MAX, &mut [0]).is_err());
        reader.read(2047, &mut [0]).unwrap();
        assert_eq!(reader.count.get(), LIMIT);
        assert_eq!(scan(reader.file, 2048).unwrap_err(), "geometry");
    }

    #[test]
    fn controlled_ext4() {
        let tmp = Temp::new("ext4");
        let tree = tmp.0.join("tree");
        let image = tmp.0.join("fixture.ext4");
        fs::create_dir(&tree).unwrap();
        let source = tree.join("solution.py");
        let write = |path: &Path, data: &[u8], mode| {
            fs::write(path, data).unwrap();
            fs::set_permissions(path, fs::Permissions::from_mode(mode)).unwrap();
        };
        write(&tree.join("tomo-fixture"), b"marker\n", 0o644);
        write(&tree.join("test_solution.py"), b"test", 0o644);
        write(&source, &[b'x'; 512], 0o644);
        let inspect = || {
            let status = Command::new("mkfs.ext4")
                .args(["-q", "-F", "-d"])
                .arg(&tree)
                .arg(&image)
                .arg("32M")
                .output()
                .unwrap();
            assert!(status.status.success());
            scan(File::open(&image).unwrap(), 32 * MIB)
        };
        let report = inspect().unwrap();
        assert_eq!(report.marker, "marker\n");
        assert_eq!(report.source, "x".repeat(512));
        assert_eq!(report.test, "test");
        assert!((1024..=LIMIT).contains(&report.bytes_read));
        assert!(!report.needs_recovery);
        assert_eq!(
            scan(File::open(&image).unwrap(), 16 * MIB).unwrap_err(),
            "geometry"
        );
        write(&source, &[b'x'; 513], 0o644);
        assert_eq!(inspect().unwrap_err(), "metadata");
        write(&source, b"bad mode", 0o755);
        assert_eq!(inspect().unwrap_err(), "metadata");
        fs::remove_file(&source).unwrap();
        symlink("test_solution.py", &source).unwrap();
        assert_eq!(inspect().unwrap_err(), "metadata");
    }
}

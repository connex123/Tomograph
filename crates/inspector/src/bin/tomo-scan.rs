//! Check task-v1 or hash repo-v1 or repo-pair-v1 candidates from a quiescent, trusted inspector attachment.
//! The CLI only accepts whole virtio block devices. Never mount or execute input.
use ext4_view::{Ext4, Ext4Read, FileType};
use serde::Serialize;
use sha2::{Digest, Sha256};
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
    source_sha256: String,
    source_bytes: usize,
    scope: &'static str,
    test: String,
    bytes_read: u64,
    needs_recovery: bool,
}

#[derive(Serialize, Debug)]
struct RepoReport {
    scope: &'static str,
    source_sha256: String,
    source_bytes: usize,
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

// Check each parent before looking up any child. Only directories
// with an explicit list of children are closed to other entries.
fn directory(fs: &Ext4, path: &str, children: Option<&[&str]>) -> Result<()> {
    owned_directory(fs, path, 0o755, 0, children)
}

fn owned_directory(
    fs: &Ext4,
    path: &str,
    mode: u16,
    owner: u32,
    children: Option<&[&str]>,
) -> Result<()> {
    let meta = fs.symlink_metadata(path).map_err(|_| "lookup")?;
    if !meta.is_dir() || meta.mode() != mode || meta.uid() != owner || meta.gid() != owner {
        return Err("metadata");
    }
    if let Some(children) = children {
        let mut missing = children.to_vec();
        for item in fs.read_dir(path).map_err(|_| "directory")? {
            let entry = item.map_err(|_| "directory")?;
            let name = entry.file_name();
            let bytes: &[u8] = name.as_ref();
            if matches!(bytes, b"." | b"..") {
                continue;
            }
            let index = missing
                .iter()
                .position(|expected| expected.as_bytes() == bytes)
                .ok_or("membership")?;
            missing.swap_remove(index);
        }
        if !missing.is_empty() {
            return Err("membership");
        }
    }
    Ok(())
}

fn fixture(fs: &Ext4, path: &str, mode: u16) -> Result<String> {
    let meta = fs.symlink_metadata(path).map_err(|_| "lookup")?;
    if meta.file_type() != FileType::Regular
        || meta.mode() != mode
        || meta.uid() != 0
        || meta.gid() != 0
        || meta.len() > 512
    {
        return Err("metadata");
    }
    let bytes = fs.read(path).map_err(|_| "content")?;
    if bytes.len() as u64 != meta.len() {
        return Err("content");
    }
    String::from_utf8(bytes).map_err(|_| "encoding")
}

// ext4-view 1.0 does not expose i_links_count. For clean, immutable
// fixtures only, walk the same fixed paths from inode 2. Accept only
// traditional descriptor tables and small directories with inline extent
// trees of depth zero. A layout we cannot cross-check is never a pass.
struct Links {
    reader: Reader,
    block: u64,
    table: u64,
    descriptor: u64,
    inode_size: u64,
    per_group: u64,
    inodes: u32,
}

fn le16(b: &[u8], offset: usize) -> u16 {
    u16::from_le_bytes([b[offset], b[offset + 1]])
}
fn le32(b: &[u8], offset: usize) -> u32 {
    u32::from_le_bytes([b[offset], b[offset + 1], b[offset + 2], b[offset + 3]])
}

impl Links {
    fn inode(&mut self, id: u32) -> Result<[u8; 128]> {
        if id == 0 || id > self.inodes {
            return Err("inode");
        }
        let n = u64::from(id - 1);
        let offset = self.table + (n / self.per_group) * self.descriptor;
        let mut group = [0; 64];
        self.reader
            .read(offset, &mut group[..self.descriptor as usize])
            .map_err(|_| "group")?;
        // All accepted filesystems fit in 32-bit physical block indices.
        let base = u64::from(le32(&group, 8));
        if base == 0 || le32(&group, 40) != 0 {
            return Err("group");
        }
        let mut inode = [0; 128];
        self.reader
            .read(
                base * self.block + (n % self.per_group) * self.inode_size,
                &mut inode,
            )
            .map_err(|_| "inode")?;
        Ok(inode)
    }

    fn find(&mut self, parent: u32, name: &[u8]) -> Result<u32> {
        let inode = self.inode(parent)?;
        let ext = &inode[40..100];
        let entries = usize::from(le16(ext, 2));
        let size = u64::from(le32(&inode, 4));
        if le16(&inode, 0) & 0xf000 != 0x4000
            || le32(&inode, 32) & 0x80000 == 0
            || le16(ext, 0) != 0xf30a
            || le16(ext, 6) != 0
            || !(1..=4).contains(&entries)
            || le32(&inode, 108) != 0
            || size == 0
            || size > 64 * self.block
            || size % self.block != 0
        {
            return Err("layout");
        }
        let mut logical = 0;
        let mut found = None;
        let mut buf = vec![0; self.block as usize];
        for e in ext[12..].chunks_exact(12).take(entries) {
            let blocks = u64::from(le16(e, 4));
            if u64::from(le32(e, 0)) != logical
                || blocks == 0
                || logical + blocks > size / self.block
                || le16(e, 6) != 0
            {
                return Err("extent");
            }
            for i in 0..blocks {
                let offset = (u64::from(le32(e, 8)) + i) * self.block;
                self.reader
                    .read(offset, &mut buf)
                    .map_err(|_| "directory")?;
                let mut rest = buf.as_slice();
                while !rest.is_empty() {
                    if rest.len() < 8 {
                        return Err("directory");
                    }
                    let len = usize::from(le16(rest, 4));
                    let end = 8 + usize::from(rest[6]);
                    if len < end || len > rest.len() || len % 4 != 0 {
                        return Err("directory");
                    }
                    let id = le32(rest, 0);
                    if id != 0 && &rest[8..end] == name && found.replace(id).is_some() {
                        return Err("duplicate");
                    }
                    rest = &rest[len..];
                }
            }
            logical += blocks;
        }
        if logical * self.block != size {
            return Err("extent");
        }
        found.ok_or("lookup")
    }

    fn single(&mut self, parent: u32, name: &[u8]) -> Result<()> {
        let id = self.find(parent, name)?;
        let inode = self.inode(id)?;
        let links = le16(&inode, 26);
        if le16(&inode, 0) & 0xf000 != 0x8000 || links != 1 {
            return Err("links");
        }
        Ok(())
    }
}

fn filesystem(file: File, size: u64) -> Result<(Ext4, Links)> {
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
    if sb[56..58] == [0x53, 0xef] && (flags & 4 != 0 || sb[58..60] != [1, 0] || word(232) != 0) {
        return Err("dirty");
    }
    if size > MAX_SIZE
        || sb[56..58] != [0x53, 0xef]
        || flags & 0x40 == 0
        || log > 2
        || blocks == 0
        || word(336) != 0
        || blocks * (1024 << log) > size
        || word(32) < 1024
        || word(40) == 0
    {
        return Err("geometry");
    }
    // Only the opt-in drill binary can pause inside an actual scan. The
    // one-byte signal is never an inspection result, even on timeout.
    #[cfg(feature = "fault-drills")]
    if std::env::var_os("TOMO_PAUSE_SCAN").as_deref()
        == Some(std::ffi::OsStr::new("after-superblock"))
    {
        use std::io::Write;
        let mut out = std::io::stdout().lock();
        out.write_all(b"!")
            .and_then(|_| out.flush())
            .map_err(|_| "signal")?;
        std::thread::sleep(std::time::Duration::from_secs(60));
        return Err("interrupted");
    }
    let block = 1024u64 << log;
    let descriptor = if flags & 0x80 != 0 {
        u64::from(le16(&sb, 254))
    } else {
        32
    };
    let inode_size = u64::from(le16(&sb, 88));
    if flags & 0x10 != 0
        || !matches!(descriptor, 32 | 64)
        || inode_size < 128
        || inode_size > block
        || !inode_size.is_power_of_two()
    {
        return Err("layout");
    }
    let links = Links {
        reader: Reader {
            file: reader.file.try_clone().map_err(|_| "device")?,
            size: blocks * block,
            count: count.clone(),
        },
        block,
        table: if block == 1024 { 2048 } else { block },
        descriptor,
        inode_size,
        per_group: u64::from(word(40)),
        inodes: word(0),
    };
    let fs = Ext4::load(Box::new(reader)).map_err(|_| "filesystem")?;
    Ok((fs, links))
}

#[derive(Serialize, Debug)]
struct SourceFile {
    sha256: String,
    bytes: usize,
}

#[derive(Serialize, Debug)]
struct RepoPairReport {
    scope: &'static str,
    files: std::collections::BTreeMap<&'static str, SourceFile>,
    bytes_read: u64,
    needs_recovery: bool,
}

const OWNER: u32 = 65534;

fn repo_work(fs: &Ext4, links: &mut Links, names: &[&str]) -> Result<u32> {
    directory(fs, "/tomo-repository", None)?;
    owned_directory(fs, "/tomo-repository/work", 0o700, OWNER, Some(names))?;
    let root = links.find(2, b"tomo-repository")?;
    links.find(root, b"work")
}

fn repo_source(fs: &Ext4, links: &mut Links, work: u32, name: &str) -> Result<SourceFile> {
    let path = format!("/tomo-repository/work/{name}");
    let meta = fs.symlink_metadata(path.as_str()).map_err(|_| "lookup")?;
    if meta.file_type() != FileType::Regular
        || meta.mode() != 0o600
        || meta.uid() != OWNER
        || meta.gid() != OWNER
        || !(1..=8192).contains(&meta.len())
    {
        return Err("metadata");
    }
    links.single(work, name.as_bytes())?;
    let bytes = fs.read(path.as_str()).map_err(|_| "content")?;
    if bytes.len() as u64 != meta.len() {
        return Err("content");
    }
    Ok(SourceFile {
        sha256: format!("{:x}", Sha256::digest(&bytes)),
        bytes: bytes.len(),
    })
}

fn scan_repo(file: File, size: u64) -> Result<RepoReport> {
    let (fs, mut links) = filesystem(file, size)?;
    let work = repo_work(&fs, &mut links, &["candidate.py"])?;
    let source = repo_source(&fs, &mut links, work, "candidate.py")?;
    Ok(RepoReport {
        scope: "repo-v1",
        source_sha256: source.sha256,
        source_bytes: source.bytes,
        bytes_read: links.reader.count.get(),
        needs_recovery: false,
    })
}

fn scan_repo_pair(file: File, size: u64) -> Result<RepoPairReport> {
    const NAMES: [&str; 2] = ["balance.py", "journal.py"];
    // Both reads and all metadata checks share one device and one I/O budget.
    let (fs, mut links) = filesystem(file, size)?;
    let work = repo_work(&fs, &mut links, &NAMES)?;
    let mut files = std::collections::BTreeMap::new();
    for name in NAMES {
        files.insert(name, repo_source(&fs, &mut links, work, name)?);
    }
    Ok(RepoPairReport {
        scope: "repo-pair-v1",
        files,
        bytes_read: links.reader.count.get(),
        needs_recovery: false,
    })
}

fn scan(file: File, size: u64) -> Result<Report> {
    let (fs, mut links) = filesystem(file, size)?;
    directory(&fs, "/testbed", Some(&["solution.py", "tests", ".policy"]))?;
    directory(&fs, "/testbed/tests", Some(&["test_solution.py"]))?;
    directory(&fs, "/opt", None)?;
    directory(&fs, "/opt/deps", Some(&[]))?;
    if fixture(&fs, "/testbed/.policy", 0o600)? != "frozen\n" {
        return Err("policy");
    }
    let source = fixture(&fs, "/testbed/solution.py", 0o644)?;
    let marker = fixture(&fs, "/tomo-fixture", 0o644)?;
    let test = fixture(&fs, "/testbed/tests/test_solution.py", 0o644)?;
    let task = links.find(2, b"testbed")?;
    let tests = links.find(task, b"tests")?;
    links.single(2, b"tomo-fixture")?;
    links.single(task, b".policy")?;
    links.single(tests, b"test_solution.py")?;
    links.single(task, b"solution.py")?;
    Ok(Report {
        marker,
        scope: "task-v1",
        source_sha256: format!("{:x}", Sha256::digest(source.as_bytes())),
        source_bytes: source.len(),
        source,
        test,
        bytes_read: links.reader.count.get(),
        needs_recovery: false,
    })
}

fn run() -> Result<String> {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    enum Scope {
        Task,
        Repo,
        Pair,
    }
    let (path, slot, size, scope) = match args.as_slice() {
        [path, slot, size] => (path, slot, size, Scope::Task),
        [path, slot, size, flag] if flag == "--repo" => (path, slot, size, Scope::Repo),
        [path, slot, size, flag] if flag == "--repo-pair" => (path, slot, size, Scope::Pair),
        _ => return Err("arguments"),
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
    match scope {
        Scope::Task => serde_json::to_string(&scan(file, size)?),
        Scope::Repo => serde_json::to_string(&scan_repo(file, size)?),
        Scope::Pair => serde_json::to_string(&scan_repo_pair(file, size)?),
    }
    .map_err(|_| "output")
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

    fn edit_image(image: &Path, commands: &str) {
        let script = image.with_extension("commands");
        fs::write(&script, commands).unwrap();
        let output = Command::new("debugfs")
            .args(["-w", "-f"])
            .arg(script)
            .arg(image)
            .output()
            .unwrap();
        assert!(output.status.success());
    }

    fn build_image(tree: &Path, image: &Path, block_size: &str) {
        let status = Command::new("mkfs.ext4")
            .args(["-q", "-F", "-b", block_size, "-d"])
            .arg(tree)
            .arg(image)
            .arg("32M")
            .output()
            .unwrap();
        assert!(status.status.success());
    }

    #[test]
    fn repository_candidate() {
        let tmp = Temp::new("repository");
        let tree = tmp.0.join("tree");
        let image = tmp.0.join("fixture.ext4");
        let root = tree.join("tomo-repository");
        let work = root.join("work");
        let source = work.join("candidate.py");
        fs::create_dir_all(&work).unwrap();
        fs::set_permissions(&root, fs::Permissions::from_mode(0o755)).unwrap();
        fs::set_permissions(&work, fs::Permissions::from_mode(0o700)).unwrap();
        fs::write(root.join("manifest"), b"unrelated").unwrap();
        let write = |bytes: &[u8]| {
            fs::write(&source, bytes).unwrap();
            fs::set_permissions(&source, fs::Permissions::from_mode(0o600)).unwrap();
        };
        let load = || scan_repo(File::open(&image).unwrap(), 32 * MIB);
        let build = |block: &str| {
            build_image(&tree, &image, block);
            edit_image(
                &image,
                "set_inode_field /tomo-repository uid 0
set_inode_field /tomo-repository gid 0
set_inode_field /tomo-repository/work uid 65534
set_inode_field /tomo-repository/work gid 65534
set_inode_field /tomo-repository/work/candidate.py uid 65534
set_inode_field /tomo-repository/work/candidate.py gid 65534
",
            );
            load()
        };
        for n in [1, 5234, 8192] {
            let bytes = vec![b'X'; n];
            write(&bytes);
            let report = build(if n == 1 { "1024" } else { "4096" }).unwrap();
            assert!((1024..=LIMIT).contains(&report.bytes_read));
            assert_eq!(
                serde_json::to_value(&report).unwrap(),
                serde_json::json!({
                    "scope":"repo-v1",
                    "source_sha256":format!("{:x}", Sha256::digest(&bytes)),
                    "source_bytes":n,
                    "bytes_read":report.bytes_read,
                    "needs_recovery":false
                })
            );
        }
        assert!(scan(File::open(&image).unwrap(), 32 * MIB).is_err());
        for command in [
            "set_inode_field /tomo-repository uid 1",
            "set_inode_field /tomo-repository mode 040777",
            "set_inode_field /tomo-repository/work mode 040755",
            "set_inode_field /tomo-repository/work gid 0",
            "set_inode_field /tomo-repository/work/candidate.py uid 0",
            "set_inode_field /tomo-repository/work/candidate.py mode 0100644",
        ] {
            edit_image(&image, command);
            assert_eq!(load().unwrap_err(), "metadata");
            build("4096").unwrap();
        }
        for n in [0, 8193] {
            write(&vec![b'x'; n]);
            assert_eq!(build("4096").unwrap_err(), "metadata");
        }
        write(b"candidate");
        let extra = work.join(".extra");
        fs::write(&extra, b"extra").unwrap();
        assert_eq!(build("4096").unwrap_err(), "membership");
        fs::remove_file(extra).unwrap();
        fs::hard_link(&source, tree.join("alias")).unwrap();
        assert_eq!(build("4096").unwrap_err(), "links");
        fs::remove_file(&source).unwrap();
        symlink("../../alias", &source).unwrap();
        assert_eq!(build("4096").unwrap_err(), "metadata");
    }

    #[test]
    fn repository_pair() {
        let tmp = Temp::new("repository-pair");
        let tree = tmp.0.join("tree");
        let image = tmp.0.join("pair.ext4");
        let root = tree.join("tomo-repository");
        let work = root.join("work");
        let balance = work.join("balance.py");
        let journal = work.join("journal.py");
        fs::create_dir_all(&work).unwrap();
        fs::set_permissions(&root, fs::Permissions::from_mode(0o755)).unwrap();
        fs::set_permissions(&work, fs::Permissions::from_mode(0o700)).unwrap();
        let write = |path: &Path, bytes: &[u8]| {
            fs::write(path, bytes).unwrap();
            fs::set_permissions(path, fs::Permissions::from_mode(0o600)).unwrap();
        };
        let load = || scan_repo_pair(File::open(&image).unwrap(), 32 * MIB);
        let build = |block: &str| {
            build_image(&tree, &image, block);
            let mut commands = String::new();
            for (path, owner) in [
                ("", 0),
                ("/work", 65534),
                ("/work/journal.py", 65534),
                ("/work/balance.py", 65534),
            ] {
                for field in ["uid", "gid"] {
                    commands.push_str(&format!(
                        "set_inode_field /tomo-repository{path} {field} {owner}\n"
                    ));
                }
            }
            edit_image(&image, &commands);
            load()
        };
        write(
            &balance,
            include_bytes!("../../../../fixtures/multifile-case/after/balance.py.txt"),
        );
        write(
            &journal,
            include_bytes!("../../../../fixtures/multifile-case/after/journal.py.txt"),
        );
        for block in ["1024", "4096"] {
            let report = build(block).unwrap();
            assert!((1024..=LIMIT).contains(&report.bytes_read));
            assert_eq!(
                serde_json::to_string(&report).unwrap(),
                format!(
                    r#"{{"scope":"repo-pair-v1","files":{{"balance.py":{{"sha256":"407d70b64e33187092883b821ad0fff4275987e7500b9ff125c2135e51971896","bytes":195}},"journal.py":{{"sha256":"3973945affe796a977ca3aeee755e8639c12847081c013ec03b6cf7ad3d2aec6","bytes":474}}}},"bytes_read":{},"needs_recovery":false}}"#,
                    report.bytes_read
                )
            );
            assert_eq!(
                scan_repo(File::open(&image).unwrap(), 32 * MIB).unwrap_err(),
                "membership"
            );
        }
        for command in [
            "set_inode_field /tomo-repository/work gid 0",
            "set_inode_field /tomo-repository/work/balance.py uid 0",
            "set_inode_field /tomo-repository/work/journal.py mode 0100644",
        ] {
            edit_image(&image, command);
            assert_eq!(load().unwrap_err(), "metadata");
            build("4096").unwrap();
        }
        write(&work.join(".extra"), b"extra");
        assert_eq!(build("4096").unwrap_err(), "membership");
        fs::remove_file(work.join(".extra")).unwrap();
        write(&balance, &[1; 8192]);
        for n in [0, 8193] {
            write(&journal, &vec![2; n]);
            assert_eq!(build("4096").unwrap_err(), "metadata");
        }
        write(&journal, &[2; 8192]);
        assert_eq!(build("4096").unwrap().files["journal.py"].bytes, 8192);
        fs::hard_link(&journal, tree.join("alias")).unwrap();
        assert_eq!(build("4096").unwrap_err(), "links");
        fs::remove_file(&journal).unwrap();
        assert_eq!(build("4096").unwrap_err(), "membership");
        symlink("../../alias", &journal).unwrap();
        assert_eq!(build("4096").unwrap_err(), "metadata");
    }

    #[test]
    fn controlled_ext4() {
        let tmp = Temp::new("ext4");
        let tree = tmp.0.join("tree");
        let image = tmp.0.join("fixture.ext4");
        fs::create_dir(&tree).unwrap();
        let task = tree.join("testbed");
        let tests = task.join("tests");
        let deps = tree.join("opt/deps");
        let source = task.join("solution.py");
        let policy = task.join(".policy");
        fs::create_dir_all(&tests).unwrap();
        fs::create_dir_all(&deps).unwrap();
        for dir in [&task, &tests, &tree.join("opt"), &deps] {
            fs::set_permissions(dir, fs::Permissions::from_mode(0o755)).unwrap();
        }
        let write = |path: &Path, data: &[u8], mode| {
            fs::write(path, data).unwrap();
            fs::set_permissions(path, fs::Permissions::from_mode(mode)).unwrap();
        };
        write(&tree.join("tomo-fixture"), b"marker\n", 0o644);
        write(&tests.join("test_solution.py"), b"test", 0o644);
        write(&policy, b"frozen\n", 0o600);
        write(&source, &[b'x'; 512], 0o644);
        let load = || scan(File::open(&image).unwrap(), 32 * MIB);
        let edit = |commands: &str| edit_image(&image, commands);
        let build = |block_size: &str| {
            build_image(&tree, &image, block_size);
            // mkfs -d copies host ownership even for unprivileged CI users.
            let mut commands = String::new();
            for path in [
                "/tomo-fixture",
                "/testbed",
                "/testbed/solution.py",
                "/testbed/tests",
                "/testbed/tests/test_solution.py",
                "/testbed/.policy",
                "/opt",
                "/opt/deps",
            ] {
                for field in ["uid", "gid"] {
                    commands.push_str(&format!("set_inode_field {path} {field} 0\n"));
                }
            }
            edit(&commands);
            load()
        };
        let inspect = || build("1024");
        assert_eq!(build("4096").unwrap().source_bytes, 512);
        let report = inspect().unwrap();
        assert_eq!(report.scope, "task-v1");
        assert_eq!(report.source_bytes, 512);
        assert_eq!(
            report.source_sha256,
            format!("{:x}", Sha256::digest([b'x'; 512]))
        );
        assert_eq!(report.marker, "marker\n");
        assert_eq!(report.source, "x".repeat(512));
        assert_eq!(report.test, "test");
        assert!((1024..=LIMIT).contains(&report.bytes_read));
        assert!(!report.needs_recovery);
        assert_eq!(
            scan(File::open(&image).unwrap(), 16 * MIB).unwrap_err(),
            "geometry"
        );
        for command in [
            "set_inode_field /testbed uid 1",
            "set_inode_field /testbed/solution.py gid 42",
            "set_inode_field /opt/deps mode 040700",
        ] {
            edit(command);
            assert_eq!(load().unwrap_err(), "metadata");
            inspect().unwrap();
        }
        let writable = OpenOptions::new().write(true).open(&image).unwrap();
        writable.write_all_at(&[4], 1024 + 96).unwrap();
        assert_eq!(load().unwrap_err(), "dirty");
        drop(writable);
        use std::os::unix::ffi::OsStrExt;
        for extra in [
            task.join(".hidden"),
            tests.join("extra"),
            deps.join("extra"),
            task.join(std::ffi::OsStr::from_bytes(&[0xff])),
        ] {
            write(&extra, b"extra", 0o644);
            assert_eq!(inspect().unwrap_err(), "membership");
            fs::remove_file(extra).unwrap();
        }
        write(&policy, b"frozen", 0o600);
        assert_eq!(inspect().unwrap_err(), "policy");
        write(&policy, b"frozen\n", 0o644);
        assert_eq!(inspect().unwrap_err(), "metadata");
        write(&policy, b"frozen\n", 0o600);
        write(&source, &[b'x'; 513], 0o644);
        assert_eq!(inspect().unwrap_err(), "metadata");
        write(&source, b"hard link", 0o644);
        let alias = tree.join("external-alias");
        fs::hard_link(&source, &alias).unwrap();
        assert_eq!(inspect().unwrap_err(), "links");
        fs::remove_file(alias).unwrap();
        write(&source, b"bad mode", 0o755);
        assert_eq!(inspect().unwrap_err(), "metadata");
        fs::remove_file(&source).unwrap();
        symlink("tests/test_solution.py", &source).unwrap();
        assert_eq!(inspect().unwrap_err(), "metadata");
    }
}

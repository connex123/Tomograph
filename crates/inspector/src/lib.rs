//! Mount-free comparison of clean, bounded synthetic ext4 images.
use ext4_view::{Ext4, Ext4Read, FileType};
use serde::Serialize;
use sha2::{Digest, Sha256};
use std::{
    cell::Cell,
    collections::{BTreeMap, BTreeSet},
    error::Error,
    fs::File,
    os::unix::fs::{FileExt, MetadataExt},
    path::Path,
    rc::Rc,
};

const MIB: u64 = 1024 * 1024;
type ResultOf<T> = Result<T, Box<dyn Error + Send + Sync>>;
type Tree = BTreeMap<Vec<u8>, Entry>;

struct Meter {
    file: File,
    read: Rc<Cell<u64>>,
}
impl Ext4Read for Meter {
    fn read(&mut self, offset: u64, data: &mut [u8]) -> ResultOf<()> {
        let total = self.read.get() + data.len() as u64;
        if total > 256 * MIB {
            return Err("physical read budget exceeded".into());
        }
        self.file.read_exact_at(data, offset)?;
        self.read.set(total);
        Ok(())
    }
}

#[derive(PartialEq, Serialize)]
struct Entry {
    kind: &'static str,
    mode: u16,
    uid: u32,
    gid: u32,
    sha256: Option<String>,
    link_target: Option<Vec<u8>>,
}

#[derive(Default, Serialize)]
struct Stats {
    paths: usize,
    logical_bytes: u64,
    bytes_read: u64,
}

fn open(path: &Path) -> ResultOf<(Ext4, Rc<Cell<u64>>)> {
    let expected = path.symlink_metadata()?;
    if !expected.is_file() {
        return Err("expected regular image file".into());
    }
    let file = File::open(path)?;
    let opened = file.metadata()?;
    if !opened.is_file() || (opened.dev(), opened.ino()) != (expected.dev(), expected.ino()) {
        return Err("image changed during open".into());
    }
    let size = opened.len();
    if !(2048..=256 * MIB).contains(&size) {
        return Err("image size outside supported range".into());
    }
    let mut sb = [0u8; 1024];
    file.read_exact_at(&mut sb, 1024)?;
    let u16at = |i: usize| u16::from_le_bytes([sb[i], sb[i + 1]]);
    let u32at = |i: usize| u32::from_le_bytes([sb[i], sb[i + 1], sb[i + 2], sb[i + 3]]);
    if u16at(56) != 0xef53 || u32at(96) & 0x40 == 0 {
        return Err("expected ext4 with extents".into());
    }
    if u16at(58) != 1 || u32at(96) & 4 != 0 || u32at(232) != 0 {
        return Err("dirty filesystem or pending journal recovery".into());
    }
    // Reject implausible geometry before the library allocates group descriptors.
    let log = u32at(24);
    let blocks = u32at(4) as u64;
    if log > 2
        || blocks == 0
        || u32at(336) != 0
        || u32at(32) < 1024
        || u32at(40) == 0
        || blocks * (1024 << log) > size
    {
        return Err("unsupported or truncated filesystem geometry".into());
    }
    let read = Rc::new(Cell::new(1024));
    let fs = Ext4::load(Box::new(Meter {
        file,
        read: read.clone(),
    }))?;
    Ok((fs, read))
}

fn scan(path: &Path) -> ResultOf<(Tree, Stats)> {
    let (fs, read) = open(path)?;
    let mut stats = Stats::default();
    let mut tree = Tree::new();
    let mut todo = vec![(b"/".to_vec(), 0usize)];
    while let Some((path, depth)) = todo.pop() {
        let raw = path.as_slice();
        let meta = fs.symlink_metadata(raw)?;
        let mut data = Entry {
            kind: "directory",
            mode: meta.mode(),
            uid: meta.uid(),
            gid: meta.gid(),
            sha256: None,
            link_target: None,
        };
        match meta.file_type() {
            FileType::Directory => {
                for item in fs.read_dir(raw)? {
                    let item = item?;
                    let name = item.file_name();
                    let bytes: &[u8] = name.as_ref();
                    if bytes == b"." || bytes == b".." {
                        continue;
                    }
                    let child = item.path();
                    if depth >= 32
                        || child.as_ref().len() > 512
                        || tree.len() + todo.len() + 1 >= 4096
                    {
                        return Err("depth, path or entry budget exceeded".into());
                    }
                    todo.push((child.as_ref().to_vec(), depth + 1));
                }
            }
            FileType::Regular => {
                if meta.len() > 16 * MIB || stats.logical_bytes + meta.len() > 64 * MIB {
                    return Err("file or logical byte budget exceeded".into());
                }
                let bytes = fs.read(raw)?;
                if bytes.len() as u64 != meta.len() {
                    return Err("short file read".into());
                }
                stats.logical_bytes += meta.len();
                data.kind = "file";
                data.sha256 = Some(format!("{:x}", Sha256::digest(bytes)));
            }
            FileType::Symlink => {
                if meta.len() > 4096 {
                    return Err("symlink target too long".into());
                }
                data.kind = "symlink";
                data.link_target = Some(fs.read_link(raw)?.as_ref().to_vec());
            }
            other => return Err(format!("unsupported file type {other:?}").into()),
        }
        if tree.insert(path, data).is_some() {
            return Err("duplicate path".into());
        }
    }
    stats.paths = tree.len();
    stats.bytes_read = read.get();
    Ok((tree, stats))
}

#[derive(Serialize)]
struct Change<'a> {
    kind: &'static str,
    path: Option<&'a str>,
    path_bytes: &'a [u8],
    before: Option<&'a Entry>,
    after: Option<&'a Entry>,
}

#[derive(Serialize)]
struct Report<'a> {
    version: u8,
    coverage: &'static str,
    excluded: &'static [&'static str],
    before: Stats,
    after: Stats,
    changes: Vec<Change<'a>>,
}

pub fn diff(before: &Path, after: &Path) -> Result<String, String> {
    compare(before, after, None)
}

/// For controlled fixture images, verify the exact candidate bytes even if
/// unchanged. This does not infer hard-link topology or authenticate the builder.
pub fn diff_batch_fixture(
    before: &Path,
    after: &Path,
    original: &[u8],
    candidate: &[u8],
) -> Result<String, String> {
    compare(
        before,
        after,
        Some(Fixture {
            original,
            candidate,
            test: None,
        }),
    )
}

struct Fixture<'a> {
    original: &'a [u8],
    candidate: &'a [u8],
    test: Option<(&'a [u8], &'a [u8])>,
}

/// Recheck both local controller images against the complete fixture, including
/// unchanged paths. Returns the same JSON as `diff` after successful validation.
/// This checks visible entries, not filesystem provenance or hard-link topology.
pub fn verify_batch_images(
    before: &Path,
    after: &Path,
    original: &[u8],
    candidate: &[u8],
    test_before: &[u8],
    test_after: &[u8],
) -> Result<String, String> {
    if [original, candidate, test_before, test_after]
        .iter()
        .any(|bytes| bytes.len() as u64 > 16 * MIB)
    {
        return Err("fixture input exceeds file budget".into());
    }
    compare(
        before,
        after,
        Some(Fixture {
            original,
            candidate,
            test: Some((test_before, test_after)),
        }),
    )
}

fn verify_tree(tree: &Tree, test: &[u8]) -> Result<(), String> {
    let directories = ["/", "/lost+found", "/testbed", "/opt", "/opt/deps"];
    // The solution is checked by the common fixture verifier. The exact
    // cardinality plus membership rules also exclude shared unreported files.
    if tree.len() != directories.len() + 2
        || directories.iter().any(|path| {
            tree.get(path.as_bytes())
                .is_none_or(|e| e.kind != "directory")
        })
    {
        return Err("unexpected fixture tree".into());
    }
    let entry = tree
        .get(b"/testbed/test_solution.py".as_slice())
        .ok_or("missing fixture test")?;
    let digest = format!("{:x}", Sha256::digest(test));
    if entry.kind != "file" || entry.mode != 0o644 || entry.sha256.as_ref() != Some(&digest) {
        return Err("unexpected fixture test content, type or permissions".into());
    }
    Ok(())
}

fn compare(before: &Path, after: &Path, fixture: Option<Fixture<'_>>) -> Result<String, String> {
    let (left, a) = scan(before).map_err(|e| format!("before scan failed: {e}"))?;
    let (right, b) = scan(after).map_err(|e| format!("after scan failed: {e}"))?;
    if let Some(fixture) = fixture {
        if let Some((test_before, test_after)) = fixture.test {
            verify_tree(&left, test_before)?;
            verify_tree(&right, test_after)?;
            for (path, entry) in &left {
                let other = right.get(path).ok_or("missing fixture path")?;
                if (entry.mode, entry.uid, entry.gid) != (other.mode, other.uid, other.gid) {
                    return Err("unexpected fixture metadata change".into());
                }
            }
        }
        for (tree, expected) in [(&left, fixture.original), (&right, fixture.candidate)] {
            for root in ["/testbed", "/opt/deps"] {
                if tree
                    .get(root.as_bytes())
                    .is_none_or(|e| e.kind != "directory")
                {
                    return Err(format!("missing protected directory {root}"));
                }
            }
            let entry = tree
                .get(b"/testbed/solution.py".as_slice())
                .ok_or("missing solution")?;
            let digest = format!("{:x}", Sha256::digest(expected));
            if entry.kind != "file" || entry.sha256.as_ref() != Some(&digest) || entry.mode != 0o644
            {
                return Err("unexpected fixture file content, type or permissions".into());
            }
        }
    }
    let mut changes = Vec::new();
    for path in left.keys().chain(right.keys()).collect::<BTreeSet<_>>() {
        let before = left.get(path);
        let after = right.get(path);
        if before == after {
            continue;
        }
        let kind = match (before, after) {
            (None, _) => "added",
            (_, None) => "deleted",
            _ => "modified",
        };
        changes.push(Change {
            kind,
            path: std::str::from_utf8(path).ok(),
            path_bytes: path,
            before,
            after,
        });
    }
    let report = Report {
        version: 1,
        coverage: "clean ext4 paths, file data, mode, uid, gid and symlink targets",
        excluded: &[
            "hard-link topology",
            "timestamps",
            "xattrs and ACLs",
            "unallocated and volatile state",
        ],
        before: a,
        after: b,
        changes,
    };
    let json = serde_json::to_string(&report).map_err(|e| e.to_string())?;
    if json.len() > 8 * 1024 * 1024 {
        return Err("report exceeds 8 MiB".into());
    }
    Ok(json)
}

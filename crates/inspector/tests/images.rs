use serde_json::Value;
use std::{
    ffi::OsStr,
    fs,
    os::unix::{
        ffi::OsStrExt,
        fs::{FileExt, PermissionsExt, symlink},
    },
    path::{Path, PathBuf},
    process::Command,
};
use tomo_inspector::diff;

struct Temp(PathBuf);
impl Temp {
    fn new(label: &str) -> Self {
        let root = std::env::temp_dir().join(format!("tomo-ext4-{}-{label}", std::process::id()));
        fs::create_dir(&root).unwrap();
        fs::create_dir(root.join("tree")).unwrap();
        Self(root)
    }
    fn image(&self, name: &str) -> PathBuf {
        let dest = self.0.join(name);
        let result = Command::new("mkfs.ext4")
            .args(["-q", "-F", "-d"])
            .arg(self.0.join("tree"))
            .arg(&dest)
            .arg("32M")
            .output()
            .expect("install e2fsprogs for the mount-free image tests");
        assert!(
            result.status.success(),
            "{}",
            String::from_utf8_lossy(&result.stderr)
        );
        dest
    }
}
impl Drop for Temp {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

fn compare(a: &Path, b: &Path) -> Value {
    serde_json::from_str(&diff(a, b).unwrap()).unwrap()
}

#[test]
fn matches_independent_mutations() {
    let tmp = Temp::new("changes");
    let tree = tmp.0.join("tree");
    fs::create_dir(tree.join("app")).unwrap();
    for name in ["app/src", "old", "mode", "deleted", "unchanged"] {
        let p = tree.join(name);
        fs::write(&p, "abc").unwrap();
        fs::set_permissions(p, fs::Permissions::from_mode(0o644)).unwrap();
    }
    symlink("old", tree.join("link")).unwrap();
    let a = tmp.image("a");
    fs::rename(tree.join("old"), tree.join("new")).unwrap();
    fs::remove_file(tree.join("deleted")).unwrap();
    fs::write(tree.join("app/src"), "abd").unwrap();
    fs::set_permissions(tree.join("mode"), fs::Permissions::from_mode(0o755)).unwrap();
    fs::remove_file(tree.join("link")).unwrap();
    symlink("/absent", tree.join("link")).unwrap();
    fs::hard_link(tree.join("new"), tree.join("alias")).unwrap();
    fs::write(tree.join(OsStr::from_bytes(b"\xff")), "raw").unwrap();
    let b = tmp.image("b");
    assert!(compare(&a, &a)["changes"].as_array().unwrap().is_empty());
    let report = compare(&a, &b);
    let changes = report["changes"].as_array().unwrap();
    let paths: Vec<_> = changes
        .iter()
        .map(|x| (x["path"].as_str(), x["kind"].as_str().unwrap()))
        .collect();
    assert_eq!(
        paths,
        vec![
            (Some("/alias"), "added"),
            (Some("/app/src"), "modified"),
            (Some("/deleted"), "deleted"),
            (Some("/link"), "modified"),
            (Some("/mode"), "modified"),
            (Some("/new"), "added"),
            (Some("/old"), "deleted"),
            (None, "added")
        ]
    );
    assert_eq!(
        changes[1]["before"]["sha256"],
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    );
    assert_eq!(
        changes[3]["after"]["link_target"],
        serde_json::json!(b"/absent")
    );
    assert_eq!(changes[4]["after"]["mode"], 0o755);
    assert_eq!(changes[7]["path_bytes"], serde_json::json!([47, 255]));
    assert_eq!(diff(&a, &b), diff(&a, &b));
}

#[test]
fn refuse_dirty_or_truncated_image() {
    let tmp = Temp::new("dirty");
    let image = tmp.image("clean");
    let bad = tmp.0.join("bad");
    fs::copy(&image, &bad).unwrap();
    let f = fs::OpenOptions::new().write(true).open(&bad).unwrap();
    f.write_all_at(&[0, 0], 1024 + 58).unwrap();
    assert!(diff(&image, &bad).unwrap_err().contains("dirty"));
    f.set_len(256).unwrap();
    assert!(diff(&bad, &image).unwrap_err().contains("size"));
}

#[test]
fn reject_large_sparse_file() {
    let tmp = Temp::new("budget");
    fs::File::create(tmp.0.join("tree/sparse"))
        .unwrap()
        .set_len(17 * 1024 * 1024)
        .unwrap();
    let image = tmp.image("large");
    assert!(diff(&image, &image).unwrap_err().contains("budget"));
}

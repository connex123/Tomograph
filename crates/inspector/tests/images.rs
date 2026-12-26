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

#[test]
fn controller_fixture_checks_both_complete_trees() {
    use tomo_inspector::verify_batch_images;
    let tmp = Temp::new("batch");
    let tree = tmp.0.join("tree");
    fs::create_dir_all(tree.join("opt/deps")).unwrap();
    fs::create_dir(tree.join("testbed")).unwrap();
    let code = tree.join("testbed/solution.py");
    let test = tree.join("testbed/test_solution.py");
    fs::write(&code, "bug").unwrap();
    fs::set_permissions(&code, fs::Permissions::from_mode(0o644)).unwrap();
    fs::write(&test, "# original test").unwrap();
    fs::set_permissions(&test, fs::Permissions::from_mode(0o644)).unwrap();
    let base = tmp.image("base");
    let check = |a: &Path, b: &Path, candidate: &[u8], tests: &[u8]| {
        verify_batch_images(a, b, b"bug", candidate, b"# original test", tests)
    };
    assert_eq!(
        check(&base, &base, b"bug", b"# original test").unwrap(),
        diff(&base, &base).unwrap()
    );
    fs::write(&code, "repair").unwrap();
    let repair = tmp.image("repair");
    assert_eq!(
        check(&base, &repair, b"repair", b"# original test").unwrap(),
        diff(&base, &repair).unwrap()
    );
    assert!(check(&repair, &repair, b"repair", b"# original test").is_err());
    assert!(check(&base, &repair, b"bug", b"# original test").is_err());
    fs::write(&code, "bug").unwrap();
    fs::write(&test, "# replaced test").unwrap();
    let tamper = tmp.image("tamper");
    assert!(check(&base, &tamper, b"bug", b"# replaced test").is_ok());
    assert!(check(&base, &tamper, b"bug", b"# original test").is_err());
    assert!(check(&tamper, &tamper, b"bug", b"# replaced test").is_err());
    fs::write(&test, "# original test").unwrap();
    fs::write(tree.join("opt/deps/hidden"), "shared").unwrap();
    let shared = tmp.image("shared");
    assert!(diff(&shared, &shared).is_ok());
    assert!(check(&shared, &shared, b"bug", b"# original test").is_err());
    assert!(check(&base, &shared, b"bug", b"# original test").is_err());
    let alias = tmp.0.join("alias");
    symlink(&base, &alias).unwrap();
    assert!(check(&alias, &base, b"bug", b"# original test").is_err());
    assert!(check(&base, &tree, b"bug", b"# original test").is_err());
    fs::remove_file(tree.join("opt/deps/hidden")).unwrap();
    fs::remove_file(&test).unwrap();
    symlink("solution.py", &test).unwrap();
    let linked = tmp.image("linked");
    assert!(check(&base, &linked, b"bug", b"bug").is_err());
}

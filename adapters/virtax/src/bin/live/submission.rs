//! Closed submission language. Only reviewed, constant source bytes can reach a VM.
//! There is no general-purpose expression evaluator or shell templating.
use serde::Deserialize;
use std::{
    fs::OpenOptions,
    io::Read,
    os::unix::fs::{MetadataExt, OpenOptionsExt},
};

const MAX_BYTES: u64 = 4096;
const INVALID: &str = "expected a JSON object with aggregation=sum and dedup_key/handling of event_id/first, value/first or none/all";

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Submission {
    aggregation: String,
    dedup_key: String,
    handling: String,
}

fn compile(bytes: &[u8]) -> Result<String, String> {
    // Struct deserialization alone also accepts positional array encoding.
    if bytes.iter().find(|c| !c.is_ascii_whitespace()) != Some(&b'{') {
        return Err(INVALID.into());
    }
    // Deserialize the original bytes so duplicate field names are never collapsed.
    let spec: Submission = serde_json::from_slice(bytes).map_err(|_| INVALID)?;
    let program = match (
        spec.aggregation.as_str(),
        spec.dedup_key.as_str(),
        spec.handling.as_str(),
    ) {
        ("sum", "event_id", "first") => {
            "exec awk '!($1 in seen) { seen[$1] = 1; total += $2 } END { printf \"%.0f\\n\", total }'\n"
        }
        ("sum", "value", "first") => {
            "exec awk '!($2 in seen) { seen[$2] = 1; total += $2 } END { printf \"%.0f\\n\", total }'\n"
        }
        ("sum", "none", "all") => "exec awk '{ total += $2 } END { printf \"%.0f\\n\", total }'\n",
        _ => return Err(INVALID.into()),
    };
    Ok(program.to_owned())
}

/// Read an operator-selected path. Its final component must be a standalone
/// regular file. Bound the read even if the file grows after the metadata check.
pub fn load(path: &str) -> Result<String, String> {
    // Skip devices before opening them. Recheck the identity on the actual
    // descriptor, since a name can be replaced between these operations.
    let initial = std::fs::symlink_metadata(path).map_err(|_| "cannot stat submission path")?;
    if !initial.is_file() {
        return Err("submission requires a regular file".into());
    }
    let file = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK | libc::O_NOCTTY)
        .open(path)
        .map_err(|_| "cannot open submission file")?;
    let meta = file.metadata().map_err(|_| "cannot stat submission file")?;
    if initial.dev() != meta.dev() || initial.ino() != meta.ino() {
        return Err("submission file changed before opening".into());
    }
    if !meta.is_file() || meta.nlink() != 1 || !(1..=MAX_BYTES).contains(&meta.len()) {
        return Err("submission requires a regular single-link file of 1 to 4096 bytes".into());
    }
    let mut bytes = Vec::with_capacity(meta.len() as usize);
    let read = file
        .take(MAX_BYTES + 1)
        .read_to_end(&mut bytes)
        .map_err(|_| "cannot read submission file")?;
    if read as u64 != meta.len() {
        return Err("submission size changed during read".into());
    }
    compile(&bytes)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{
        fs,
        io::Write,
        os::unix::fs::symlink,
        process::{Command, Stdio},
    };
    const GOOD: &str = include_str!("../../../examples/correct.json");
    const BUGGY: &str = include_str!("../../../examples/buggy.json");

    #[test]
    fn duplicate_and_equal_valued_events_distinguish_each_choice() {
        for (spec, expected) in [
            (GOOD.to_owned(), b"14\n".as_slice()),
            (GOOD.replace("event_id", "value"), b"7\n"),
            (BUGGY.to_owned(), b"21\n"),
        ] {
            let mut child = Command::new("/bin/sh")
                .args(["-ec", &compile(spec.as_bytes()).unwrap()])
                .stdin(Stdio::piped())
                .stdout(Stdio::piped())
                .spawn()
                .unwrap();
            child
                .stdin
                .take()
                .unwrap()
                .write_all(b"1 7\n2 7\n1 7\n")
                .unwrap();
            let out = child.wait_with_output().unwrap();
            assert!(out.status.success());
            assert_eq!(out.stdout, expected);
        }
    }

    #[test]
    fn rejects_ambiguous_and_executable_inputs() {
        for raw in [
            r#"["sum","event_id","first"]"#.into(),
            "null".into(),
            "{}".into(),
            GOOD.replace("event_id", "none"),
            GOOD.replace("sum", "sum; echo unexpected"),
            GOOD.replace("first", "$(id)"),
            GOOD.replace("first", "first\\u0000"),
            GOOD.replace('{', r#"{"handling":"all","#),
            GOOD.replace('{', r#"{"handl\u0069ng":"first","#),
            GOOD.replace('{', r#"{"script":"code","#),
            format!("{GOOD}{BUGGY}"),
        ] {
            assert!(compile(raw.as_bytes()).is_err());
        }
        assert!(compile(&[b'{', 0xff, b'}']).is_err());
    }

    #[test]
    fn requires_regular_bounded_submission_file() {
        let dir = std::env::temp_dir().join(format!("tomo-submission-{}", std::process::id()));
        fs::create_dir(&dir).unwrap();
        let check = |name: &str| load(dir.join(name).to_str().unwrap());
        let path = dir.join("input");
        fs::write(&path, format!("{GOOD:4096}")).unwrap();
        assert_eq!(check("input").unwrap(), compile(GOOD.as_bytes()).unwrap());
        symlink(&path, dir.join("alias")).unwrap();
        assert!(check("alias").is_err());
        assert!(check(".").is_err());
        assert!(
            Command::new("mkfifo")
                .arg(dir.join("pipe"))
                .status()
                .unwrap()
                .success()
        );
        assert!(check("pipe").is_err());
        assert!(load("/dev/null").is_err());
        fs::write(&path, format!("{GOOD:4097}")).unwrap();
        assert!(check("input").is_err());
        fs::write(&path, GOOD).unwrap();
        fs::hard_link(&path, dir.join("other")).unwrap();
        assert!(check("other").is_err());
        fs::remove_dir_all(&dir).unwrap();
    }
}

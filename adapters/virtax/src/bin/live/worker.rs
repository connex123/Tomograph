//! Trusted static fixture transport. The operator must pin a reviewed build.
//! ELF checks constrain the executable format, they do not attest the program.
use super::{Lab, Result, exec};
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::{fs::OpenOptions, io::Read, os::unix::fs::OpenOptionsExt};
use virtax::Exec;

const MAX: u64 = 3 * 1024 * 1024;
pub const START: &str = r#"
umask 077
ulimit -c 0
if [ -r /proc/swaps ]; then
    { read -r header; if read -r active; then exit 65; fi; } < /proc/swaps
fi
i=0
while [ ! -x /tomo-worker ]; do
    [ "$i" -lt 90 ] || exit 66
    i=$((i+1))
    sleep 1
done
[ -f /tomo-worker ] && [ ! -L /tomo-worker ] || exit 67
exec /tomo-worker serve
"#;

const INSTALL: &str = r#"
umask 077
set -C
for f in /tomo-worker /tomo-worker.pending; do
    [ ! -e "$f" ] && [ ! -L "$f" ] || exit 68
done
cat > /tomo-worker.pending
actual=$(sha256sum /tomo-worker.pending)
[ "${actual%% *}" = "$1" ] || exit 69
chmod 0555 /tomo-worker.pending
mv /tomo-worker.pending /tomo-worker
sync
"#;

// A restored socket can already be listening. On a cold boot an old socket
// inode can exist briefly, so probe with a read-only ping before any mutation.
const CALL: &str = r#"
ulimit -c 0
i=0
until [ -S /run/tomo-worker.sock ] && /tomo-worker client ping </dev/null >/dev/null 2>&1; do
    [ "$i" -lt 10 ] || exit 70
    i=$((i+1))
    sleep 1
done
exec /tomo-worker client "$@"
"#;

fn hex(s: &str) -> bool {
    s.len() == 64
        && s.bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

fn static_amd64(data: &[u8]) -> bool {
    if data.len() < 64 || &data[..7] != b"\x7fELF\x02\x01\x01" {
        return false;
    }
    let short = |i: usize| u16::from_le_bytes([data[i], data[i + 1]]);
    let word = |i: usize| u64::from_le_bytes(data[i..i + 8].try_into().unwrap());
    let entry = word(24);
    let count = short(56) as usize;
    if !matches!(short(16), 2 | 3)
        || short(18) != 62
        || data[20..24] != 1u32.to_le_bytes()
        || short(52) != 64
        || short(54) != 56
        || !(1..=128).contains(&count)
        || entry == 0
        || word(32) < 64
        || word(32) > data.len() as u64
    {
        return false;
    }
    let begin = word(32) as usize;
    if begin + 56 * count > data.len() {
        return false;
    }
    let mut executable = false;
    for i in (begin..begin + 56 * count).step_by(56) {
        let kind = u32::from_le_bytes(data[i..i + 4].try_into().unwrap());
        let offset = word(i + 8);
        let size = word(i + 32);
        if offset > data.len() as u64 || size > data.len() as u64 - offset {
            return false;
        }
        match kind {
            1 => {
                // PT_LOAD
                if size > word(i + 40) {
                    return false;
                }
                let vaddr = word(i + 16);
                executable |= data[i + 4] & 1 != 0 && entry >= vaddr && entry - vaddr < size;
            }
            2 => {
                // Static PIE may carry PT_DYNAMIC relocations, but no DT_NEEDED.
                if !size.is_multiple_of(16) {
                    return false;
                }
                let mut terminated = false;
                for pos in (offset as usize..(offset + size) as usize).step_by(16) {
                    match word(pos) {
                        0 => {
                            terminated = true;
                            break;
                        }
                        1 => return false,
                        _ => {}
                    }
                }
                if !terminated {
                    return false;
                }
            }
            3 => return false, // PT_INTERP
            _ => {}
        }
    }
    executable
}

pub fn load(path: &str, digest: &str) -> Result<Vec<u8>> {
    let expected = digest.strip_prefix("sha256:").unwrap_or(digest);
    if !hex(expected) {
        return Err("invalid worker checksum".into());
    }
    let file = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK | libc::O_NOCTTY)
        .open(path)
        .map_err(|_| "worker file unavailable")?;
    let meta = file.metadata().map_err(|_| "worker metadata unavailable")?;
    if !meta.is_file() || !(64..=MAX).contains(&meta.len()) {
        return Err("invalid worker file size or type".into());
    }
    let mut bytes = Vec::new();
    file.take(MAX + 1)
        .read_to_end(&mut bytes)
        .map_err(|_| "worker read failed")?;
    if bytes.len() as u64 != meta.len() || format!("{:x}", Sha256::digest(&bytes)) != expected {
        return Err("worker checksum or length mismatch".into());
    }
    if !static_amd64(&bytes) {
        return Err("expected a static x86-64 executable".into());
    }
    Ok(bytes)
}

pub async fn install(lab: &Lab, id: &str, bytes: Vec<u8>) -> Result<()> {
    if bytes.len() as u64 > MAX || !static_amd64(&bytes) {
        return Err("invalid worker executable".into());
    }
    let hash = format!("{:x}", Sha256::digest(&bytes));
    let cmd = Exec::new(["/bin/sh", "-ec", INSTALL, "install", &hash]);
    let output = exec(&lab.client, id, cmd, bytes).await?;
    if !output.is_empty() {
        return Err("unexpected worker installation output".into());
    }
    Ok(())
}

fn marker(s: &str) -> bool {
    (1..=64).contains(&s.len())
        && s.bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"-_.".contains(&b))
}

fn allowed(args: &[&str], bytes: usize) -> bool {
    match args {
        ["prepare", size, label] => {
            bytes == 32
                && marker(label)
                && size
                    .parse::<u32>()
                    .is_ok_and(|n| (1..=10000).contains(&n) && n.to_string() == *size)
        }
        ["ping"] => bytes == 0,
        ["seal", barrier] => bytes == 0 && hex(barrier),
        ["confirm", barrier, nonce] => bytes == 0 && hex(barrier) && hex(nonce),
        ["bind", barrier, session] => {
            bytes == 0 && hex(barrier) && hex(session) && barrier != session
        }
        ["session", session, command @ ..] => bytes == 0 && hex(session) && batch_command(command),
        command => bytes == 0 && batch_command(command),
    }
}

fn batch_command(args: &[&str]) -> bool {
    match args {
        ["increment" | "reset"] => true,
        ["mark", label] => marker(label),
        ["query", nonce] => hex(nonce),
        _ => false,
    }
}

fn response(bytes: &[u8], args: &[&str]) -> Result<Value> {
    const INVALID: &str = "unexpected worker response";
    let line = bytes
        .strip_suffix(b"\n")
        .filter(|v| v.len() <= 512)
        .ok_or(INVALID)?;
    let v: Value = serde_json::from_slice(line).map_err(|_| INVALID)?;
    // The worker serializes serde_json::Value in canonical order. This also
    // rejects duplicate keys, diagnostics and extra output on the same stream.
    if v.to_string().as_bytes() != line {
        return Err(INVALID.into());
    }
    match args {
        ["seal", barrier] | ["confirm", barrier, _] => {
            let n = v["n"]
                .as_u64()
                .filter(|n| (1..=10000).contains(n))
                .ok_or(INVALID)?;
            let label = v["marker"].as_str().filter(|s| marker(s)).ok_or(INVALID)?;
            // Sealing is restricted to an unmodified, prepared batch.
            let mut expected = serde_json::json!({
                "status":"held", "barrier":barrier, "n":n, "marker":label,
                "sum":n*(n+1)/2, "flushed":true
            });
            if args[0] == "confirm" {
                let digest = v["digest"].as_str().filter(|s| hex(s)).ok_or(INVALID)?;
                expected["digest"] = serde_json::json!(digest);
            }
            return (v == expected).then_some(v).ok_or_else(|| INVALID.into());
        }
        ["bind", barrier, session] => {
            let expected =
                serde_json::json!({"status":"bound","barrier":barrier,"session":session});
            return (v == expected).then_some(v).ok_or_else(|| INVALID.into());
        }
        ["query", _] | ["session", _, "query", _] => {}
        _ => {
            return (v == serde_json::json!({"status":"ok"}))
                .then_some(v)
                .ok_or_else(|| INVALID.into());
        }
    }
    let fields = v.as_object().ok_or(INVALID)?;
    if fields.len() != 5
        || !fields.contains_key("sum")
        || !fields.contains_key("digest")
        || !v["marker"].as_str().is_some_and(marker)
        || !v["n"].as_u64().is_some_and(|n| (1..=10000).contains(&n))
    {
        return Err(INVALID.into());
    }
    match v["status"].as_str() {
        Some("ready") if v["sum"].as_u64().is_some() && v["digest"].as_str().is_some_and(hex) => {
            Ok(v)
        }
        Some("empty") if v["sum"].is_null() && v["digest"].is_null() => Ok(v),
        _ => Err(INVALID.into()),
    }
}

pub async fn call(lab: &Lab, id: &str, args: &[&str], input: Vec<u8>) -> Result<Value> {
    if !allowed(args, input.len()) {
        return Err("invalid worker request".into());
    }
    let cmd = Exec::new(
        ["/bin/sh", "-ec", CALL, "worker"]
            .into_iter()
            .chain(args.iter().copied()),
    );
    let output = exec(&lab.client, id, cmd, input).await?;
    response(&output, args)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn sample_elf() -> Vec<u8> {
        let mut data = vec![0; 192];
        data[..7].copy_from_slice(b"\x7fELF\x02\x01\x01");
        data[16] = 3;
        data[18] = 62;
        data[20] = 1;
        data[24] = 8;
        data[32] = 64;
        data[52] = 64;
        data[54] = 56;
        data[56] = 2;
        data[64] = 1;
        data[68] = 5;
        data[96] = 192;
        data[104] = 192;
        data[120] = 2;
        data[128] = 176;
        data[152] = 16;
        data
    }

    #[test]
    fn bounds_and_linker_checks() {
        let good = sample_elf();
        assert!(static_amd64(&good));
        for end in 0..good.len() {
            assert!(!static_amd64(&good[..end]));
        }
        for (i, b) in [
            (4, 1),
            (18, 183),
            (68, 4),
            (39, 255),
            (120, 3),
            (176, 1),
            (159, 255),
        ] {
            let mut changed = good.clone();
            changed[i] = b;
            assert!(!static_amd64(&changed));
        }
    }

    #[test]
    fn executable_is_checked_against_pinned_hash() {
        let path = std::env::temp_dir().join(format!("tomo-elf-{}", std::process::id()));
        let name = path.to_str().unwrap();
        let good = sample_elf();
        let hash = format!("{:x}", Sha256::digest(&good));
        let mut f = std::fs::File::create_new(&path).unwrap();
        std::io::Write::write_all(&mut f, &good).unwrap();
        assert_eq!(load(name, &hash).unwrap(), good);
        assert!(load(name, &"0".repeat(64)).is_err());
        f.set_len(MAX + 1).unwrap();
        assert!(load(name, &hash).is_err());
        std::fs::remove_file(path).unwrap();
    }

    #[test]
    fn only_expected_payloads_cross_the_boundary() {
        assert!(allowed(&["prepare", "10000", "base"], 32));
        assert!(allowed(&["query", &"aa".repeat(32)], 0));
        assert!(!allowed(&["prepare", "1", "base"], 31));
        assert!(!allowed(&["ping"], 32));
        assert!(!allowed(&["mark", "$bad"], 0));
        assert!(!allowed(&["query", "short"], 0));
        assert!(response(b"{\"status\":\"ok\"}\n", &["ping"]).is_ok());
        for bad in [
            b"{\"status\":\"ok\",\"status\":\"ok\"}\n".as_slice(),
            b"{\"status\":\"ok\",\"value\":\"secret\"}\n",
            b"secret",
        ] {
            assert_eq!(
                response(bad, &["ping"]).unwrap_err(),
                "unexpected worker response"
            );
        }
        let mut row = json!({"status":"empty","marker":"base","digest":null,"n":17,"sum":null});
        let check = |v: &Value| response(format!("{v}\n").as_bytes(), &["query", &"aa".repeat(32)]);
        assert!(check(&row).is_ok());
        row["status"] = json!("ready");
        assert!(check(&row).is_err());
        row["sum"] = json!(153);
        row["digest"] = json!("aa".repeat(32));
        assert!(check(&row).is_ok());
        row["untrusted"] = json!("secret");
        assert!(check(&row).is_err());
    }

    #[test]
    fn checkpoint_commands_are_framed_and_scoped() {
        let barrier = "aa".repeat(32);
        let session = "bb".repeat(32);
        let nonce = "cc".repeat(32);
        for args in [
            &["seal", &barrier][..],
            &["confirm", &barrier, &nonce],
            &["bind", &barrier, &session],
            &["session", &session, "query", &nonce],
            &["session", &session, "mark", "base"],
            &["session", &session, "increment"],
            &["session", &session, "reset"],
        ] {
            assert!(allowed(args, 0));
            assert!(!allowed(args, 1));
        }
        for args in [
            &["seal", &"A".repeat(64)][..],
            &["confirm", &barrier],
            &["confirm", "short", &nonce],
            &["confirm", &barrier, &nonce.to_uppercase()],
            &["confirm", &barrier, &nonce, "extra"],
            &["session", &session, "confirm", &barrier, &nonce],
            &["bind", &barrier, &barrier],
            &["bind", &barrier, "short"],
            &["session", "short", "increment"],
            &["session", &session, "query", "bad"],
            &["session", &session, "seal", &barrier],
            &["session", &session, "ping"],
            &["session", &session, "prepare", "1", "base"],
            &["session", &session, "session", &session, "reset"],
            &["session", &session, "increment", "extra"],
        ] {
            assert!(!allowed(args, 0));
        }
        let query = json!({"status":"ready","marker":"base","digest":nonce,"n":2,"sum":3});
        let bytes = format!("{query}\n");
        assert!(response(bytes.as_bytes(), &["session", &session, "query", &nonce]).is_ok());
        assert!(response(bytes.as_bytes(), &["session", &session, "increment"]).is_err());
    }

    #[test]
    fn checkpoint_replies_require_the_exact_binding_and_flushed_batch() {
        let barrier = "aa".repeat(32);
        let session = "bb".repeat(32);
        let held = json!({"status":"held","barrier":barrier,"n":17,"marker":"base","sum":153,"flushed":true});
        let bound = json!({"status":"bound","barrier":barrier,"session":session});
        let seal = ["seal", barrier.as_str()];
        let bind = ["bind", barrier.as_str(), session.as_str()];
        let check = |v: &Value, args: &[&str]| response(format!("{v}\n").as_bytes(), args);
        let nonce = "cc".repeat(32);
        let confirm = ["confirm", &barrier, &nonce];
        let mut confirmed = held.clone();
        confirmed["digest"] = json!("dd".repeat(32));
        assert_eq!(check(&confirmed, &confirm).unwrap(), confirmed);
        assert!(check(&confirmed, &seal).is_err());
        assert!(check(&held, &confirm).is_err());
        assert!(check(&confirmed, &["confirm", &session, &nonce]).is_err());
        for digest in [
            json!(null),
            json!("short"),
            json!("AB".repeat(32)),
            json!("zz".repeat(32)),
        ] {
            let mut changed = confirmed.clone();
            changed["digest"] = digest;
            assert!(check(&changed, &confirm).is_err());
        }
        assert_eq!(check(&held, &seal).unwrap(), held);
        assert_eq!(check(&bound, &bind).unwrap(), bound);
        assert!(check(&held, &bind).is_err());
        assert!(check(&bound, &seal).is_err());
        assert!(check(&bound, &["bind", &session, &barrier]).is_err());
        assert!(check(&bound, &["bind", &barrier, &"cc".repeat(32)]).is_err());
        assert!(check(&held, &["seal", &session]).is_err());
        for (key, bad) in [
            ("status", json!("ok")),
            ("flushed", json!(false)),
            ("flushed", json!(1)),
            ("n", json!(0)),
            ("n", json!(17.0)),
            ("sum", json!(154)),
            ("marker", json!("")),
            ("extra", json!("unknown")),
        ] {
            let mut changed = held.clone();
            changed[key] = bad;
            assert!(check(&changed, &seal).is_err());
            changed["digest"] = confirmed["digest"].clone();
            assert!(check(&changed, &confirm).is_err());
        }
        let mut changed = bound;
        changed["extra"] = json!(false);
        assert!(check(&changed, &bind).is_err());
    }

    #[test]
    fn shell_syntax() {
        for script in [START, INSTALL, CALL] {
            assert!(
                std::process::Command::new("/bin/sh")
                    .args(["-n", "-c", script])
                    .status()
                    .unwrap()
                    .success()
            );
        }
    }
}

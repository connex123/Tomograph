use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    env, fs,
    io::{self, Read, Write},
    net::Shutdown,
    os::unix::{
        fs::{FileTypeExt, PermissionsExt},
        net::{UnixListener, UnixStream},
    },
    path::{Path, PathBuf},
    time::Duration,
};

struct Batch {
    challenge: [u8; 32],
    sum: u64,
}

fn invalid() -> io::Error {
    io::Error::new(
        io::ErrorKind::InvalidInput,
        "invalid fixture request or state",
    )
}

fn marker(value: &str) -> io::Result<&str> {
    if !(1..=64).contains(&value.len())
        || !value
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"-_.".contains(&b))
    {
        return Err(invalid());
    }
    Ok(value)
}

// One serial writer. A complete rename and directory sync precede each acknowledgment.
fn store(root: &Path, sequence: &[u64], label: &str) -> io::Result<()> {
    let path = root.join("pending");
    let mut file = fs::File::create(&path)?;
    serde_json::to_writer(&mut file, &(sequence, marker(label)?))?;
    file.sync_all()?;
    fs::rename(path, root.join("batch.json"))?;
    fs::File::open(root)?.sync_all()
}

fn load(root: &Path) -> io::Result<(Vec<u64>, String)> {
    let (sequence, label): (Vec<u64>, String) =
        serde_json::from_reader(fs::File::open(root.join("batch.json"))?)?;
    if !(1..=10_000).contains(&sequence.len())
        || sequence.iter().copied().ne(1..=sequence.len() as u64)
    {
        return Err(invalid());
    }
    marker(&label)?;
    Ok((sequence, label))
}

fn digest(batch: &Batch, nonce: &str) -> io::Result<String> {
    let mut bytes = [0; 32];
    for (i, b) in bytes.iter_mut().enumerate() {
        *b = u8::from_str_radix(&nonce[i * 2..i * 2 + 2], 16).map_err(|_| invalid())?;
    }
    let result = Sha256::new()
        .chain_update(b"tomograph/worker/v1")
        .chain_update(batch.challenge)
        .chain_update(bytes)
        .chain_update(batch.sum.to_be_bytes())
        .finalize();
    Ok(format!("{result:x}"))
}

fn request(root: &Path, state: &mut Option<Batch>, payload: &[u8]) -> io::Result<Value> {
    let split = payload
        .iter()
        .position(|&b| b == b'\n')
        .ok_or_else(invalid)?;
    let args = std::str::from_utf8(&payload[..split])
        .map_err(|_| invalid())?
        .split(' ')
        .collect::<Vec<_>>();
    let body = &payload[split + 1..];
    if !body.is_empty() && args.first() != Some(&"prepare") {
        return Err(invalid());
    }
    match args.as_slice() {
        ["prepare", count, label]
            if state.is_none() && !root.join("batch.json").try_exists()? =>
        {
            let challenge = body.try_into().map_err(|_| invalid())?;
            let n = count.parse::<u64>().map_err(|_| invalid())?;
            if !(1..=10_000).contains(&n) {
                return Err(invalid());
            }
            let sequence = (1..=n).collect::<Vec<_>>();
            store(root, &sequence, label)?;
            *state = Some(Batch {
                challenge,
                sum: sequence.iter().sum(),
            });
        }
        ["ping"] => {}
        ["reset"] => *state = None,
        ["increment"] => {
            let batch = state.as_mut().ok_or_else(invalid)?;
            batch.sum = batch.sum.checked_add(1).ok_or_else(invalid)?;
        }
        ["mark", label] => store(root, &load(root)?.0, label)?,
        ["query", nonce] => {
            if nonce.len() != 64 || !nonce.bytes().all(|b| b.is_ascii_hexdigit()) {
                return Err(invalid());
            }
            let (sequence, label) = load(root)?;
            let answer = state.as_ref().map(|s| digest(s, nonce)).transpose()?;
            return Ok(json!({
                "status": if state.is_some() {"ready"} else {"empty"},
                "n": sequence.len(),
                "marker": label,
                "sum": state.as_ref().map(|s|s.sum),
                "digest": answer
            }));
        }
        _ => return Err(invalid()),
    }
    Ok(json!({"status":"ok"}))
}

fn serve(root: &Path, socket: &Path) -> io::Result<()> {
    fs::create_dir_all(root)?;
    fs::create_dir_all(socket.parent().ok_or_else(invalid)?)?;
    if socket.try_exists()? {
        if !fs::symlink_metadata(socket)?.file_type().is_socket() {
            return Err(invalid());
        }
        match UnixStream::connect(socket) {
            Err(e) if e.kind() == io::ErrorKind::ConnectionRefused => fs::remove_file(socket)?,
            _ => {
                return Err(io::Error::new(
                    io::ErrorKind::AddrInUse,
                    "worker socket occupied",
                ));
            }
        }
    }
    let listener = UnixListener::bind(socket)?;
    fs::set_permissions(socket, fs::Permissions::from_mode(0o600))?;
    let mut state = None;
    for stream in listener.incoming() {
        let mut stream = stream?;
        stream.set_read_timeout(Some(Duration::from_secs(3)))?;
        stream.set_write_timeout(Some(Duration::from_secs(3)))?;
        let mut payload = Vec::new();
        if Read::by_ref(&mut stream)
            .take(257)
            .read_to_end(&mut payload)
            .is_err()
            || payload.len() > 256
        {
            continue;
        }
        let reply =
            request(root, &mut state, &payload).unwrap_or_else(|_| json!({"status":"error"}));
        let _ = writeln!(stream, "{reply}");
    }
    Ok(())
}

fn client(socket: &Path, args: &[String]) -> io::Result<()> {
    if args.iter().any(|s| s.chars().any(char::is_whitespace)) {
        return Err(invalid());
    }
    let mut stream = UnixStream::connect(socket)?;
    stream.set_read_timeout(Some(Duration::from_secs(5)))?;
    writeln!(stream, "{}", args.join(" "))?;
    if args[0] == "prepare" {
        let mut challenge = Vec::new();
        io::stdin().take(33).read_to_end(&mut challenge)?;
        if challenge.len() != 32 {
            return Err(invalid());
        }
        stream.write_all(&challenge)?;
    }
    stream.shutdown(Shutdown::Write)?;
    let reply: Value = serde_json::from_reader(stream.take(4096))?;
    if reply["status"] == "error" {
        return Err(invalid());
    }
    println!("{reply}");
    Ok(())
}

fn main() -> io::Result<()> {
    let base = PathBuf::from(env::var_os("TOMO_ROOT").unwrap_or_else(|| "/".into()));
    let socket = base.join("run/tomo-worker.sock");
    let args = env::args().skip(1).collect::<Vec<_>>();
    match args.as_slice() {
        [mode] if mode == "serve" => serve(&base.join("var/lib/tomo-worker"), &socket),
        [mode, rest @ ..] if mode == "client" && !rest.is_empty() => client(&socket, rest),
        _ => Err(invalid()),
    }
}

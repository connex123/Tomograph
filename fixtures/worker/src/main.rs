use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    env, fs,
    io::{self, Read, Write},
    net::Shutdown,
    os::unix::{
        fs::{FileTypeExt, MetadataExt, OpenOptionsExt, PermissionsExt},
        net::{UnixListener, UnixStream},
    },
    path::{Path, PathBuf},
    time::Duration,
};

// The largest encoded 1..=10000 sequence and a 64-byte label fit in 49 KiB.
const MAX_BATCH_BYTES: u64 = 64 * 1024;
const MAX_REPLY_BYTES: u64 = 4096;

struct Batch {
    n: usize,
    challenge: [u8; 32],
    sum: u64,
}

// This gate is volatile. A restored worker inherits Held, but a cold boot
// cannot acquire a session from the durable batch alone.
enum Gate {
    Open,
    Prepared(String),
    Held { barrier: String, marker: String },
    Bound(String),
}

fn token(value: &str) -> bool {
    value.len() == 64
        && value
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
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
    let label = marker(label)?;
    let path = root.join("pending");
    // A killed writer can leave an uncommitted temporary file. Never follow
    // an existing link or truncate a file that belongs to another path.
    match fs::symlink_metadata(&path) {
        Ok(meta) if meta.is_file() && meta.nlink() == 1 => fs::remove_file(&path)?,
        Ok(_) => return Err(invalid()),
        Err(e) if e.kind() == io::ErrorKind::NotFound => {}
        Err(e) => return Err(e),
    }
    let mut file = fs::OpenOptions::new()
        .create_new(true)
        .write(true)
        .mode(0o600)
        .open(&path)?;
    serde_json::to_writer(&mut file, &(sequence, label))?;
    file.sync_all()?;
    fs::rename(path, root.join("batch.json"))?;
    fs::File::open(root)?.sync_all()
}

fn read_batch(root: &Path) -> io::Result<(fs::File, Vec<u8>)> {
    let path = root.join("batch.json");
    let meta = fs::symlink_metadata(&path)?;
    if !meta.is_file() || meta.nlink() != 1 || meta.len() > MAX_BATCH_BYTES {
        return Err(invalid());
    }
    let file = fs::File::open(path)?;
    let opened = file.metadata()?;
    if (meta.dev(), meta.ino()) != (opened.dev(), opened.ino()) {
        return Err(invalid());
    }
    let mut bytes = Vec::new();
    (&file).take(MAX_BATCH_BYTES + 1).read_to_end(&mut bytes)?;
    if bytes.len() as u64 > MAX_BATCH_BYTES {
        return Err(invalid());
    }
    Ok((file, bytes))
}

// Check the complete bytes written by prepare, even if a later edit would
// decode to the same JSON. Synchronize the exact file descriptor we checked.
fn confirm_batch(root: &Path, batch: &Batch, label: &str) -> io::Result<()> {
    let (file, bytes) = read_batch(root)?;
    let sequence = (1..=batch.n as u64).collect::<Vec<_>>();
    if bytes != serde_json::to_vec(&(sequence, label))?
        || !matches!(fs::symlink_metadata(root.join("pending")), Err(e) if e.kind()==io::ErrorKind::NotFound)
    {
        return Err(invalid());
    }
    file.sync_all()?;
    fs::File::open(root)?.sync_all()
}

fn load(root: &Path, state: &Option<Batch>) -> io::Result<(Vec<u64>, String)> {
    let (_, bytes) = read_batch(root)?;
    let (sequence, label): (Vec<u64>, String) = serde_json::from_slice(&bytes)?;
    if !(1..=10_000).contains(&sequence.len())
        || state
            .as_ref()
            .is_some_and(|batch| sequence.len() != batch.n)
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

fn request(
    root: &Path,
    state: &mut Option<Batch>,
    gate: &mut Gate,
    payload: &[u8],
) -> io::Result<Value> {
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
    // The server serializes all requests. Once the flush succeeds, every
    // mutation is excluded until this process receives its own binding.
    let args = match (&*gate, args.as_slice()) {
        (_, ["ping"]) => return Ok(json!({"status":"ok"})),
        (Gate::Prepared(label), ["seal", barrier]) if token(barrier) => {
            let batch = state.as_ref().ok_or_else(invalid)?;
            confirm_batch(root, batch, label)?;
            let reply = json!({"status":"held", "barrier":barrier, "n":batch.n,
                "marker":label, "sum":batch.sum, "flushed":true});
            *gate = Gate::Held {
                barrier: (*barrier).into(),
                marker: label.clone(),
            };
            return Ok(reply);
        }
        (Gate::Held { barrier, marker }, ["confirm", supplied, nonce])
            if barrier == supplied && token(nonce) =>
        {
            let batch = state.as_ref().ok_or_else(invalid)?;
            confirm_batch(root, batch, marker)?;
            return Ok(json!({"status":"held", "barrier":barrier, "n":batch.n,
                "marker":marker, "sum":batch.sum, "flushed":true, "digest":digest(batch, nonce)?}));
        }
        (Gate::Held { barrier, marker }, ["bind", supplied, session])
            if barrier == supplied && token(session) && session != supplied =>
        {
            confirm_batch(root, state.as_ref().ok_or_else(invalid)?, marker)?;
            *gate = Gate::Bound((*session).into());
            return Ok(json!({"status":"bound", "barrier":supplied, "session":session}));
        }
        (Gate::Bound(session), ["session", supplied, command @ ..])
            if session == supplied
                && matches!(
                    command.first(),
                    Some(&("query" | "increment" | "mark" | "reset"))
                ) =>
        {
            command
        }
        (Gate::Open | Gate::Prepared(_), command) => command,
        _ => return Err(invalid()),
    };
    match args {
        ["prepare", count, label]
            if state.is_none()
                && matches!(fs::symlink_metadata(root.join("batch.json")),Err(e) if e.kind() == io::ErrorKind::NotFound) =>
        {
            let challenge = body.try_into().map_err(|_| invalid())?;
            let n = count.parse::<u64>().map_err(|_| invalid())?;
            if !(1..=10_000).contains(&n) {
                return Err(invalid());
            }
            let sequence = (1..=n).collect::<Vec<_>>();
            store(root, &sequence, label)?;
            *state = Some(Batch {
                n: sequence.len(),
                challenge,
                sum: sequence.iter().sum(),
            });
            *gate = Gate::Prepared((*label).into());
            return Ok(json!({"status":"ok"}));
        }
        ["reset"] => *state = None,
        ["increment"] => {
            let batch = state.as_mut().ok_or_else(invalid)?;
            batch.sum = batch.sum.checked_add(1).ok_or_else(invalid)?;
        }
        ["mark", label] => store(root, &load(root, state)?.0, label)?,
        ["query", nonce] => {
            if nonce.len() != 64 || !nonce.bytes().all(|b| b.is_ascii_hexdigit()) {
                return Err(invalid());
            }
            let (sequence, label) = load(root, state)?;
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
    // An unscoped mutation consumes eligibility even when a mark is
    // subsequently restored to its original value. Never drop a live fence.
    if matches!(gate, Gate::Prepared(_)) {
        *gate = Gate::Open;
    }
    Ok(json!({"status":"ok"}))
}

fn serve(root: &Path, socket: &Path) -> io::Result<()> {
    fs::create_dir_all(root)?;
    fs::create_dir_all(socket.parent().ok_or_else(invalid)?)?;
    if socket.try_exists()? {
        let original = fs::symlink_metadata(socket)?;
        if !original.file_type().is_socket() {
            return Err(invalid());
        }
        match UnixStream::connect(socket) {
            Err(e) if e.kind() == io::ErrorKind::ConnectionRefused => {
                let current = fs::symlink_metadata(socket)?;
                if (original.dev(), original.ino()) != (current.dev(), current.ino()) {
                    return Err(invalid());
                }
                fs::remove_file(socket)?;
            }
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
    let mut gate = Gate::Open;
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
        let reply = request(root, &mut state, &mut gate, &payload)
            .unwrap_or_else(|_| json!({"status":"error"}));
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
    let mut bytes = Vec::new();
    stream.take(MAX_REPLY_BYTES + 1).read_to_end(&mut bytes)?;
    if bytes.len() as u64 > MAX_REPLY_BYTES {
        return Err(invalid());
    }
    let reply: Value = serde_json::from_slice(&bytes)?;
    let command = if args[0] == "session" {
        args.get(2).ok_or_else(invalid)?.as_str()
    } else {
        args[0].as_str()
    };
    if !matches!(
        (command, reply["status"].as_str()),
        ("seal" | "confirm", Some("held"))
            | ("bind", Some("bound"))
            | ("query", Some("ready" | "empty"))
            | (
                "ping" | "prepare" | "mark" | "increment" | "reset",
                Some("ok")
            )
    ) {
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

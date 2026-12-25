use std::{env, fs::File, io::Read, process::ExitCode};
const HELP: &str = "Usage: tomo --version | events <history.json> | verify <transcript.json>";
fn run() -> Result<(), String> {
    let args: Vec<_> = env::args().skip(1).collect();
    let (cmd, path) = match args.as_slice() {
        [opt] if opt == "--version" => {
            println!("tomo {}", env!("CARGO_PKG_VERSION"));
            return Ok(());
        }
        [opt] if opt == "--help" => {
            println!("{HELP}");
            return Ok(());
        }
        [cmd, path] if cmd == "events" || cmd == "verify" => (cmd, path),
        _ => return Err(HELP.into()),
    };
    const MAX: u64 = 8 * 1024 * 1024;
    let mut data = String::new();
    File::open(path)
        .and_then(|f| f.take(MAX + 1).read_to_string(&mut data))
        .map_err(|e| format!("{path}: {e}"))?;
    if data.len() as u64 > MAX {
        return Err("input exceeds 8 MiB".into());
    }
    if cmd == "events" {
        let s = tomo_domain::check_events(&data)?;
        println!(
            "Valid history: {} completed, {} failed, {} pending",
            s.completed, s.failed, s.pending
        );
    } else {
        tomo_verify::check(&data)?;
        println!("Fork transcript consistent (offline check only, no live qualification)");
    }
    Ok(())
}
fn main() -> ExitCode {
    match run() {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("tomo: {e}");
            ExitCode::FAILURE
        }
    }
}

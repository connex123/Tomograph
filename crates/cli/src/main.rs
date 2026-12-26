use std::{env, fs::File, io::Read, process::ExitCode};
const HELP: &str = "Usage: tomo --version | doctor | self-test\n       tomo experiment --local <new-dir> <batch-size>\n       tomo replay <report.json> | replay --evidence <experiment-dir>\n       tomo events <history.json> | verify <transcript.json | bundle-dir>\n       tomo verify-reset <transcript.json>\n       tomo demo --offline <new-dir> | grade <trial.json> | audit <inventory.json>\n       tomo diff <before.ext4> <after.ext4> (trusted fixtures only)";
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
        [cmd] if cmd == "doctor" => {
            println!("{}", tomo_collector::doctor()?);
            return Ok(());
        }
        [cmd] if cmd == "self-test" => {
            println!("{}", tomo_guest::self_test()?);
            return Ok(());
        }
        [cmd, mode, dir, n] if cmd == "experiment" && mode == "--local" => {
            let n = n.parse().map_err(|_| "expected a numeric batch size")?;
            println!(
                "{}",
                tomo_controller::experiment(dir.as_ref(), n).map_err(|e| e.to_string())?
            );
            return Ok(());
        }
        [cmd, mode, dir] if cmd == "replay" && mode == "--evidence" => {
            println!(
                "{}",
                tomo_controller::verify_evidence(dir.as_ref()).map_err(|e| e.to_string())?
            );
            return Ok(());
        }
        [cmd, mode, dir] if cmd == "demo" && mode == "--offline" => {
            tomo_verify::bundle::demo(dir.as_ref())?;
            println!(
                "Synthetic repair bundle written and verified: {dir} (no live VM or candidate execution)"
            );
            return Ok(());
        }
        [cmd, before, after] if cmd == "diff" => {
            println!("{}", tomo_inspector::diff(before.as_ref(), after.as_ref())?);
            return Ok(());
        }
        [cmd, path] if cmd == "verify" && std::path::Path::new(path).is_dir() => {
            tomo_verify::bundle::verify(path.as_ref())?;
            println!(
                "Synthetic repair bundle consistent (offline check only, no live qualification)"
            );
            return Ok(());
        }
        [cmd, path]
            if matches!(
                cmd.as_str(),
                "events" | "verify" | "verify-reset" | "audit" | "grade" | "replay"
            ) =>
        {
            (cmd, path)
        }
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
    if cmd == "replay" {
        println!(
            "{}",
            tomo_controller::verify(&data).map_err(|e| e.to_string())?
        );
    } else if cmd == "grade" {
        println!("{}", tomo_grader::grade(&data)?);
    } else if cmd == "audit" {
        println!("{}", tomo_audit::audit(&data)?);
    } else if cmd == "verify-reset" {
        tomo_verify::check_reset(&data)?;
        println!("Expected loss of A's volatile state confirmed (offline negative control only)");
    } else if cmd == "events" {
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

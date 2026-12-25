//! Linux trusted fixtures only. The public socket never accepts a command.
use super::{Method, Request, Session, Worker};
use serde::Serialize;
use std::{
    io::{self, Read},
    os::unix::{
        io::AsRawFd,
        process::{CommandExt, ExitStatusExt},
    },
    process::{Child, Command, Stdio},
    thread,
    time::{Duration, Instant},
};

const CAP: usize = 1024;
const OUTPUT: usize = 128 * 1024;

#[derive(Clone, Copy)]
enum Fixture<'a> {
    Python(&'static str, &'a str),
    Streams,
    SleepTree,
}

#[derive(Default, Serialize)]
struct Stream {
    total: usize,
    retained: usize,
    truncated: bool,
    #[serde(skip)]
    sample: Vec<u8>,
    #[serde(skip)]
    eof: bool,
}

impl Stream {
    fn drain(&mut self, pipe: &mut impl Read, cap: usize) -> io::Result<()> {
        if self.eof {
            return Ok(());
        }
        let mut buf = [0; 8192];
        // Take turns so an active writer cannot starve the other pipe or clock.
        for _ in 0..8 {
            match pipe.read(&mut buf) {
                Ok(0) => {
                    self.eof = true;
                    break;
                }
                Ok(n) => {
                    self.total += n;
                    self.sample
                        .extend_from_slice(&buf[..n.min(cap - self.retained)]);
                    self.retained = self.sample.len();
                    self.truncated = self.total > cap;
                }
                Err(e) if e.kind() == io::ErrorKind::WouldBlock => break,
                Err(e) => return Err(e),
            }
        }
        Ok(())
    }
}

#[derive(Serialize)]
struct Outcome {
    generation: u64,
    request_id: u64,
    exit: Option<i32>,
    signal: Option<i32>,
    timed_out: bool,
    elapsed_ms: u128,
    group_gone: bool,
    stdout: Stream,
    stderr: Stream,
}

fn nonblocking(pipe: &impl AsRawFd) -> io::Result<()> {
    let fd = pipe.as_raw_fd();
    // SAFETY: the borrowed pipe owns a live descriptor for both fcntl calls.
    unsafe {
        let flags = libc::fcntl(fd, libc::F_GETFL);
        if flags < 0 || libc::fcntl(fd, libc::F_SETFL, flags | libc::O_NONBLOCK) < 0 {
            return Err(io::Error::last_os_error());
        }
    }
    Ok(())
}

struct Group {
    child: Child,
    pgid: i32,
    reaped: bool,
}

impl Group {
    fn launch(f: Fixture) -> io::Result<Self> {
        let mut cmd = match f {
            Fixture::Python(script, input) => {
                let mut c = Command::new("/usr/bin/python3");
                c.args(["-I", "-S", "-B", "-c", script, input]);
                c
            }
            Fixture::Streams | Fixture::SleepTree => {
                let script = if matches!(f, Fixture::Streams) {
                    "/usr/bin/head -c 131072 /dev/zero & a=$!; /usr/bin/head -c 131072 /dev/zero >&2 & b=$!; wait $a && wait $b"
                } else {
                    // The shell reaps both children after group TERM.
                    "trap 'wait; exit 124' TERM; /bin/sleep 5 & /bin/sleep 5 & printf started; wait"
                };
                let mut c = Command::new("/bin/sh");
                c.args(["-c", script]);
                c
            }
        };
        cmd.env_clear()
            .process_group(0)
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        // SAFETY: only async-signal-safe resource limit operations before exec.
        unsafe {
            cmd.pre_exec(|| {
                for (kind, limit) in [
                    (libc::RLIMIT_CPU, 2),
                    (libc::RLIMIT_AS, 64 * 1024 * 1024),
                    (libc::RLIMIT_FSIZE, 0),
                    (libc::RLIMIT_CORE, 0),
                    (libc::RLIMIT_NOFILE, 32),
                ] {
                    let mut limits = libc::rlimit {
                        rlim_cur: 0,
                        rlim_max: 0,
                    };
                    if libc::getrlimit(kind, &mut limits) != 0 {
                        return Err(io::Error::last_os_error());
                    }
                    limits.rlim_max = limits.rlim_cur.min(limit);
                    limits.rlim_cur = limits.rlim_max;
                    if libc::setrlimit(kind, &limits) != 0 {
                        return Err(io::Error::last_os_error());
                    }
                }
                Ok(())
            });
        }
        let child = cmd.spawn()?;
        Ok(Self {
            pgid: child.id() as i32,
            child,
            reaped: false,
        })
    }

    fn signal(&self, sig: i32) -> io::Result<()> {
        // SAFETY: only target the process group created for this unreaped child.
        assert!(!self.reaped && self.pgid > 1);
        if unsafe { libc::kill(-self.pgid, sig) } != 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(())
    }
}

impl Drop for Group {
    fn drop(&mut self) {
        if !self.reaped {
            let _ = self.signal(libc::SIGKILL);
            let _ = self.child.wait();
        }
    }
}

fn run(worker: &Worker, request: &Request, fixture: Fixture) -> io::Result<Outcome> {
    if !worker.bound
        || worker.fenced
        || worker.expected.as_ref() != Some(&request.session)
        || request.id == 0
        || request.method != Method::Hello
    {
        return Err(io::Error::new(
            io::ErrorKind::PermissionDenied,
            "inactive fixture lease",
        ));
    }
    let mut group = Group::launch(fixture)?;
    let mut out = group.child.stdout.take().unwrap();
    let mut err = group.child.stderr.take().unwrap();
    nonblocking(&out)?;
    nonblocking(&err)?;
    let mut stdout = Stream::default();
    let mut stderr = Stream::default();
    let start = Instant::now();
    let cap = if matches!(fixture, Fixture::Python(..)) {
        64 * 1024
    } else {
        CAP
    };
    let limit = match fixture {
        Fixture::Streams | Fixture::Python(..) => Duration::from_secs(2),
        Fixture::SleepTree => Duration::from_millis(200),
    };
    let mut timed_out = false;
    let mut forced = false;
    loop {
        stdout.drain(&mut out, cap)?;
        stderr.drain(&mut err, cap)?;
        if stdout.eof
            && stderr.eof
            && let Some(status) = group.child.try_wait()?
        {
            group.reaped = true;
            // SAFETY: signal 0 checks group membership without sending a signal.
            let group_gone = unsafe { libc::kill(-group.pgid, 0) } == -1
                && io::Error::last_os_error().raw_os_error() == Some(libc::ESRCH);
            return Ok(Outcome {
                generation: request.session.generation,
                request_id: request.id,
                exit: status.code(),
                signal: status.signal(),
                timed_out,
                elapsed_ms: start.elapsed().as_millis(),
                group_gone,
                stdout,
                stderr,
            });
        }
        if !timed_out && start.elapsed() >= limit {
            group.signal(libc::SIGTERM)?;
            timed_out = true;
        }
        if !forced && start.elapsed() >= limit + Duration::from_millis(200) {
            group.signal(libc::SIGKILL)?;
            forced = true;
        }
        if start.elapsed() > limit + Duration::from_secs(1) {
            return Err(io::Error::other("fixture cleanup uncertain"));
        }
        thread::sleep(Duration::from_millis(2));
    }
}

fn bind_fixture(generation: u64) -> Result<(Worker, Request), String> {
    let mut nonce = [0; 32];
    std::fs::File::open("/dev/urandom")
        .and_then(|mut f| f.read_exact(&mut nonce))
        .map_err(|e| e.to_string())?;
    let session = Session {
        machine: "local-fixture".into(),
        generation,
        nonce,
        policy_digest: [2; 32],
    };
    let mut worker = Worker::default();
    worker
        .configure(session.clone())
        .map_err(|e| e.to_string())?;
    let mut req = Request {
        session,
        id: 1,
        method: Method::Bind,
    };
    if !worker.dispatch(req.clone()).accepted {
        return Err("fixture binding failed".into());
    }
    req.method = Method::Hello;
    req.id = 2;
    Ok((worker, req))
}

/// Execute only built-in local fixtures, with no command, environment or path supplied by a caller.
pub fn self_test() -> Result<String, String> {
    let (worker, mut req) = bind_fixture(1)?;
    let streams = run(&worker, &req, Fixture::Streams).map_err(|e| e.to_string())?;
    if !streams.group_gone
        || streams.timed_out
        || streams.exit != Some(0)
        || [&streams.stdout, &streams.stderr]
            .iter()
            .any(|s| s.total != OUTPUT || s.sample != [0; CAP] || !s.truncated)
    {
        return Err("stream fixture failed or cleanup uncertain".into());
    }
    req.id += 1;
    let timeout = run(&worker, &req, Fixture::SleepTree).map_err(|e| e.to_string())?;
    if !timeout.timed_out || !timeout.group_gone || timeout.stdout.sample != b"started" {
        return Err("timeout fixture failed or cleanup uncertain".into());
    }
    Ok(
        serde_json::json!({"source":"local-trusted-fixture","streams":streams,"timeout":timeout})
            .to_string(),
    )
}

/// Embedded trusted scripts only. The caller supplies one public argv data value.
/// This is a local fixture runner, never an isolation boundary for candidate code.
pub fn run_trusted_python(
    script: &'static str,
    input: &str,
    generation: u64,
) -> Result<String, String> {
    if script.len() > 65536 || input.len() > 65536 {
        return Err("fixture arguments exceed 64 KiB".into());
    }
    let (worker, req) = bind_fixture(generation)?;
    let outcome = run(&worker, &req, Fixture::Python(script, input)).map_err(|e| e.to_string())?;
    if outcome.timed_out
        || outcome.exit != Some(0)
        || !outcome.group_gone
        || outcome.stdout.truncated
        || outcome.stderr.truncated
    {
        return Err("incomplete, failed or oversized Python fixture".into());
    }
    String::from_utf8(outcome.stdout.sample).map_err(|e| e.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn local_limits_and_timeout() {
        let report: serde_json::Value = serde_json::from_str(&self_test().unwrap()).unwrap();
        assert_eq!(report["streams"]["stderr"]["retained"], CAP);
        assert_eq!(report["streams"]["stdout"]["total"], OUTPUT);
        assert_eq!(report["timeout"]["group_gone"], true);
        assert_eq!(report["timeout"]["timed_out"], true);
    }
    #[test]
    fn trusted_python_argv_and_limits() {
        let input = "one ' argument";
        assert!(run_trusted_python("pass", "", 0).is_err());
        assert_eq!(
            run_trusted_python("import sys; print(sys.argv[1])", input, 41).unwrap(),
            format!("{input}\n")
        );
        assert!(run_trusted_python("raise SystemExit(1)", "", 41).is_err());
        assert!(run_trusted_python("print('a'*65537)", "", 41).is_err());
        assert!(run_trusted_python("pass", &"a".repeat(65537), 41).is_err());
    }
    #[test]
    fn stale_execution_rejected() {
        let (mut worker, mut request) = bind_fixture(1).unwrap();
        request.session.generation += 1;
        assert!(run(&worker, &request, Fixture::Streams).is_err());
        request.session.generation -= 1;
        worker.invalidate();
        assert!(run(&worker, &request, Fixture::Streams).is_err());
    }
}

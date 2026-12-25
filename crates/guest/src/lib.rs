//! Local lifecycle harness. Its JSON is private to tests and is not a Virtax protocol.
use serde::{Deserialize, Serialize};
use std::{
    io::{self, Read, Write},
    os::unix::net::UnixStream,
    time::{Duration, Instant},
};

pub const MAX_BYTES: usize = 2048;

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Session {
    pub machine: String,
    pub generation: u64,
    pub nonce: [u8; 32],
    pub policy_digest: [u8; 32],
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Method {
    Bind,
    Hello,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Request {
    pub method: Method,
    pub id: u64,
    pub session: Session,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Reply {
    pub request: Request,
    pub accepted: bool,
}

impl Reply {
    /// The caller checks its current lease even if the guest missed a lifecycle hook.
    pub fn matches_current(&self, pending: &Request, live: &Session) -> bool {
        self.accepted && self.request == *pending && pending.session == *live
    }
}

#[derive(Clone, Debug, Default)]
pub struct Worker {
    expected: Option<Session>,
    bound: bool,
    fenced: bool,
}

fn invalid() -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, "invalid guest frame or session")
}

impl Worker {
    /// Only the trusted harness can configure an incarnation. A failed renewal
    /// closes the old session and retains its generation floor.
    pub fn configure(&mut self, next: Session) -> io::Result<()> {
        self.invalidate();
        if !(1..=128).contains(&next.machine.len())
            || !next
                .machine
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || b"-_.".contains(&c))
            || next.generation == 0
            || next.nonce == [0; 32]
            || self
                .expected
                .as_ref()
                .is_some_and(|old| next.generation <= old.generation || next.nonce == old.nonce)
        {
            return Err(invalid());
        }
        self.expected = Some(next);
        self.fenced = false;
        Ok(())
    }

    /// Invoke on fork or wake before accepting any new request.
    pub fn invalidate(&mut self) {
        self.bound = false;
        self.fenced = true;
    }

    fn dispatch(&mut self, request: Request) -> Reply {
        let valid =
            !self.fenced && request.id != 0 && self.expected.as_ref() == Some(&request.session);
        let accepted = valid && (self.bound || request.method == Method::Bind);
        if accepted {
            self.bound = true;
        }
        Reply { request, accepted }
    }

    /// One JSON request per connected stream, delimited by a write half-close.
    /// Reject the entire frame before dispatch on malformed or oversized input.
    pub fn serve_one(&mut self, mut stream: UnixStream) -> io::Result<()> {
        let deadline = Instant::now() + Duration::from_secs(2);
        let mut data = [0; MAX_BYTES + 1];
        let mut used = 0;
        loop {
            stream.set_read_timeout(Some(remaining(deadline)?))?;
            let count = stream.read(&mut data[used..])?;
            if count == 0 {
                break;
            }
            used += count;
            if used > MAX_BYTES {
                return Err(invalid());
            }
        }
        let request: Request = serde_json::from_slice(&data[..used]).map_err(|_| invalid())?;
        // An echoed request plus wrapper must also fit the frame budget.
        let preview = Reply {
            request: request.clone(),
            accepted: false,
        };
        if serde_json::to_vec(&preview)?.len() > MAX_BYTES {
            return Err(invalid());
        }
        let reply = serde_json::to_vec(&self.dispatch(request))?;
        let mut sent = 0;
        while sent < reply.len() {
            stream.set_write_timeout(Some(remaining(deadline)?))?;
            let n = stream.write(&reply[sent..])?;
            if n == 0 {
                return Err(io::ErrorKind::WriteZero.into());
            }
            sent += n;
        }
        Ok(())
    }
}

fn remaining(deadline: Instant) -> io::Result<Duration> {
    let left = deadline.saturating_duration_since(Instant::now());
    if left.is_zero() {
        return Err(io::ErrorKind::TimedOut.into());
    }
    Ok(left)
}

mod execution;
pub use execution::{run_trusted_python, self_test};
